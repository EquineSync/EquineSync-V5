"""Today's task board: the feeds already given are ticked off, two jobs are
overdue and one is urgent.

The board is the app's own. When a horse's feed plan is switched on the app
starts it at that day's meal times at the barn and lays out its feed tasks
from there, so how many are past when the seed runs depends on the hour:
until the first meal's window of the day closes, none is. This pack asks the
board which feed tasks the app itself calls overdue (``GET /tasks/today``)
and ticks each one off as the groom on that shift, at the time of day the
feed was given (``POST /tasks/bulk-complete``). It never decides what is
past: the app's clock does.

Then the manager adds three jobs on the app's own form (``POST /tasks``):

- two ordinary jobs from yesterday afternoon that nobody did. They are
  overdue all of today, whatever the hour.
- one urgent job for today whose window is the whole day, from the start of
  the barn's day to the start of the next, so it is due all of today,
  whatever the hour and however long the day is.

Every time here is the anchor's day, or the day before, at a wall-clock
time. A feed whose window ends after the seed has run goes overdue on the
board like any other: seed shortly before a capture.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from scripts.sample_barn import layout
from scripts.sample_barn.driver import StepFailed

NAME = "today"
ROWS = (3,)
PARTS = ()
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "herd")

#: A feed is ticked off this long before (negative) or after its scheduled
#: time, by meal: the morning round starts before the hour, the evening one
#: runs a little past it.
FEED_DONE_MINUTES = {"morning": -20, "evening": 10}
DEFAULT_FEED_DONE_MINUTES = 5

#: Which shift gives which meal (the cast's ``shift``).
MEAL_SHIFT = {"morning": "morning", "midday": "morning", "evening": "evening"}

#: Statuses the board gives a task whose time has gone by.
PAST = ("overdue",)

#: The board's groups a task that is not done can be in.
OPEN_GROUPS = ("overdue_critical", "due_now", "upcoming_next_4h", "later_today", "informational")


def overdue_jobs() -> Tuple[Dict[str, Any], ...]:
    """Yesterday afternoon's two jobs nobody did: (title, hour, minute, notes)."""
    return (
        {"title": f"Scrub and refill the water troughs in {layout.PADDOCKS[0]} and {layout.PADDOCKS[1]}",
         "hour": 14, "minute": 0, "notes": "Both troughs are due a scrub before the weekend."},
        {"title": "Sweep the feed room and check the grain bins for damp",
         "hour": 15, "minute": 30, "notes": "Rotate the open bags to the front."},
    )


def urgent_job() -> Dict[str, Any]:
    """Today's urgent job. Its window is the whole day."""
    return {"title": f"Mend the loose top rail on the {layout.PADDOCKS[2]} fence before turnout",
            "notes": "Keep that paddock empty until it is fixed."}


#: The overdue jobs' window: from the scheduled time to an hour after it.
JOB_WINDOW = (0, 60)
#: The urgent job is scheduled for midday.
URGENT_HOUR = 12


def urgent_window(anchor) -> Tuple[str, int, int]:
    """When the urgent job is scheduled, and how many minutes before and
    after that its window opens and closes: from the start of the anchor's
    day to the start of the next, however long the day is."""
    midday, start, end = anchor.at(0, URGENT_HOUR), anchor.at(0), anchor.at(1)
    return (midday.isoformat(), int((midday - start).total_seconds() // 60),
            int((end - midday).total_seconds() // 60))


def _on_shift(cast, shift: str) -> Optional[str]:
    """The key of the staff member who signs in and works ``shift``, or None."""
    for person in cast.people:
        if person.role == "barn_staff" and person.signs_in and person.shift == shift:
            return person.key
    return None


def _past_feeds(board: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The feed tasks the board calls overdue."""
    tasks = [task for group in OPEN_GROUPS for task in (board.get("groups") or {}).get(group) or []]
    return [task for task in tasks if task.get("category") == "feed" and task.get("status") in PAST]


def _done_at(task: Dict[str, Any]) -> str:
    """When a past feed was given: its scheduled time, moved by its meal's minutes."""
    meal = (task.get("payload") or {}).get("meal")
    scheduled = datetime.fromisoformat(task["scheduled_at"].replace("Z", "+00:00"))
    return (scheduled + timedelta(minutes=FEED_DONE_MINUTES.get(meal, DEFAULT_FEED_DONE_MINUTES))).isoformat()


def _tick_off(session, tasks: List[Dict[str, Any]]) -> int:
    if not tasks:
        return 0
    answer = session.post("/tasks/bulk-complete", {"items": [
        {"task_id": task["id"], "client_completion_id": f"sample-barn-{task['id']}", "outcome": "done",
         "completed_at": _done_at(task)} for task in tasks]})
    if answer.get("succeeded") != len(tasks):
        raise StepFailed("POST", "/tasks/bulk-complete", 200, "a feed could not be ticked off")
    return len(tasks)


def build(run) -> None:
    cast, anchor = run.cast, run.anchor
    keeper = run.driver.as_(run.made["keeper"])
    on_shift = {shift: _on_shift(cast, shift) for shift in set(MEAL_SHIFT.values())}

    # The feeds whose time has gone by, each ticked off by the groom on that shift.
    by_person: Dict[str, List[Dict[str, Any]]] = {}
    for task in _past_feeds(keeper.get("/tasks/today")):
        shift = MEAL_SHIFT.get((task.get("payload") or {}).get("meal"))
        by_person.setdefault(on_shift.get(shift) or run.made["keeper"], []).append(task)
    ticked = sum(_tick_off(run.driver.as_(key), tasks) for key, tasks in sorted(by_person.items()))

    evening = on_shift.get("evening") or run.made["keeper"]
    morning = on_shift.get("morning") or run.made["keeper"]
    jobs = []
    for job in overdue_jobs():
        jobs.append(keeper.post("/tasks", {
            "category": "custom", "title": job["title"], "notes": job["notes"],
            "scheduled_at": anchor.iso(-1, job["hour"], job["minute"]),
            "assignee_user_id": run.made["people"][evening],
            "window_minutes_before": JOB_WINDOW[0], "window_minutes_after": JOB_WINDOW[1]})["task"]["id"])
    urgent = urgent_job()
    scheduled_at, before, after = urgent_window(anchor)
    urgent_id = keeper.post("/tasks", {
        "category": "custom", "title": urgent["title"], "notes": urgent["notes"], "priority": "critical",
        "scheduled_at": scheduled_at, "assignee_user_id": run.made["people"][morning],
        "window_minutes_before": before, "window_minutes_after": after})["task"]["id"]

    run.made["today"] = {"feeds_ticked_off": ticked, "overdue": jobs, "urgent": urgent_id}
