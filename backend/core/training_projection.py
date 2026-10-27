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


def owner_plan_summary(row, horse=None):
    """The owner-facing part of a training plan: the same fields the horse ledger shows.

    The trainer's plan notes and the record's staff metadata stay internal.
    """
    horse = horse or {}
    data = row.get("data") or {}
    return {
        "id": row.get("id"),
        "horse_id": data.get("horse_id") or row.get("horse_id"),
        "horse_name": data.get("horse_name") or horse.get("name"),
        "trainer_id": data.get("trainer_user_id") or data.get("trainer_id"),
        "trainer_name": data.get("trainer_name"),
        "goal": data.get("goal"),
        "status": data.get("status") or "planned",
        "updated_at": row.get("updated_at"),
    }
