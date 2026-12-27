"""One owner-facing allowlist for explicitly shared training sessions.

Sharing makes recorded exercises, ratings and homework available. It does not
publish the trainer's internal notes or operational/guardian control fields.
Retained shared history carries recorded cancellation metadata without
changing its visibility or assigning a completion state to old logs.
"""


def owner_training_summary(row, horse=None):
    horse = horse or {}
    summary = {
        "id": row.get("id"),
        "horse_id": row.get("horse_id"),
        "horse_name": row.get("horse_name") or horse.get("name"),
        "trainer_id": row.get("trainer_id") or row.get("trainer_user_id"),
        "trainer_name": row.get("trainer_name"),
        "date": row.get("date"),
        "discipline": row.get("discipline"),
        "exercises": row.get("exercises"),
        "rating": row.get("rating"),
        "homework": row.get("homework"),
        "shared_at": row.get("owner_shared_at"),
    }
    if row.get("cancelled") is True or row.get("status") == "cancelled":
        summary["cancelled"] = True
        cancelled_at = row.get("cancelled_at")
        if isinstance(cancelled_at, str) and cancelled_at.strip():
            summary["cancelled_at"] = cancelled_at
    return summary


def session_answer(row):
    """A session as an answer to barn staff gives it: the stored row, without who logged it (``created_by_user_id``).

    That is kept for the barn's record only. Leave it out of an answer, never of a row that is compared with a stored
    one (``finance_editor_commands.assert_source_record``).
    """
    return row and {key: value for key, value in row.items() if key != "created_by_user_id"}


def owner_plan_summary(row, horse=None):
    """The owner-facing part of a training plan: the horse ledger's plan fields, plus shared notes.

    The record's staff metadata stays internal. The trainer's plan notes are
    included only when the trainer chose to share them (core/training_plan_notes.py).
    The horse ledger's owner summary lists only plans marked owner-visible, which
    nothing sets today, so it shows no plans and no notes.
    """
    horse = horse or {}
    data = row.get("data") or {}
    summary = {
        "id": row.get("id"),
        "horse_id": data.get("horse_id") or row.get("horse_id"),
        "horse_name": data.get("horse_name") or horse.get("name"),
        "trainer_id": data.get("trainer_user_id") or data.get("trainer_id"),
        "trainer_name": data.get("trainer_name"),
        "goal": data.get("goal"),
        "status": data.get("status") or "planned",
        "updated_at": row.get("updated_at"),
    }
    # The trainer's choice (founder, 26 Oct 2026): notes are shared only when exactly True.
    if row.get("notes_owner_visible") is True and isinstance(data.get("plan_notes"), str):
        summary["plan_notes"] = data["plan_notes"]
    return summary


def _plain_text(value):
    """Allowlisted text crosses only as a string: a nested value (say, a route) never does."""
    return value if isinstance(value, str) else None


def _plain_number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def owner_show_summary(row):
    """A show record on the owner's horse: the barn's own entry note, never staff metadata."""
    data = row.get("data") or {}
    return {
        "id": row.get("id"),
        "horse_id": data.get("horse_id") or row.get("horse_id"),
        "horse_name": _plain_text(data.get("horse_name")),
        "rider_name": _plain_text(data.get("rider_name")),
        "show_name": _plain_text(data.get("show_name")),
        "start_date": _plain_text(data.get("start_date")),
        "entry_status": _plain_text(data.get("entry_status")),
        "results": _plain_text(data.get("results")),
        "updated_at": _plain_text(row.get("updated_at")),
    }


# Founder, 26 Oct 2026: "Shows and riders related to events do not need to have
# gps tracking at this time". Owners never receive a track, coordinates or route.
def owner_ride_summary(row):
    data = row.get("data") or {}
    return {
        "id": row.get("id"),
        "horse_id": data.get("horse_id") or row.get("horse_id"),
        "horse_name": _plain_text(data.get("horse_name")),
        "rider_name": _plain_text(data.get("rider_name")),
        "started_at": _plain_text(data.get("started_at")),
        "distance_miles": _plain_number(data.get("distance_miles")),
        "duration_minutes": _plain_number(data.get("duration_minutes")),
    }
