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
