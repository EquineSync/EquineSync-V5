"""One owner-facing allowlist for explicitly shared training sessions.

Sharing makes recorded exercises, ratings and homework available. It does not
publish the trainer's internal notes or operational/guardian control fields.
"""


def owner_training_summary(row, horse=None):
    horse = horse or {}
    return {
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
