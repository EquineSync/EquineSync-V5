"""Community Help, second pass (FF-23-R001/R002/R004/R009/R011).

Behind ``FACILITY_FEATURES=community_help_v2``. Each rule here needs no new
product decision; the ones that do are listed in ``UNAVAILABLE`` instead of
being guessed:

* **R004 factual report.** A member says when the work was done
  (``performed_at``, an instant with an offset, not in the future). Approval
  records that time, not when the report was filed. Recorded values
  (``payload_actual``) are flat scalars only, so a report cannot smuggle a
  nested structure into the official completion.
* **R002 disclosure.** A member's board shows only the horses their scope
  covers and never the staff's task notes. Opting out flags the member's
  waiting reports for the reviewer. Approval rechecks that the reporter is
  still a current, opted-in member whose scope covers the task.
* **R001 review scope.** A trainer reviews reports on horses in their own
  roster; admins and barn managers review the whole barn.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

from fastapi import HTTPException

FEATURE = "community_help_v2"
MAX_PAYLOAD_KEYS = 20
MAX_TEXT = 500

UNAVAILABLE = {
    "photos": "Photos on a report are not available yet: there is no evidence-retention rule for member photos.",
    "unplanned_work": "Reporting work that has no task is not available yet.",
    "join_modes": "Joining by request or invitation is not available yet; members opt themselves in.",
    "qualifications": "Matching tasks to a member's qualifications is not available yet: there is no qualification rule.",
    "sms_escalation": "Escalation is in-app only until text messaging is activated.",
    "evidence_only_approval": "Approval still records the task as done; whether approval should only accept the evidence is a founder decision.",
}


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def capabilities(user_is_member: bool, user_is_reviewer: bool) -> Dict[str, Any]:
    on = enabled()
    return {"v2": on, "views": ["available", "mine", "helped"] if on else ["available"],
            "is_member": user_is_member, "is_reviewer": user_is_reviewer,
            "unavailable": dict(UNAVAILABLE) if on else {}}


def performed_at(value: Any, now: Optional[datetime] = None) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise HTTPException(422, "Say when the work was done (a date and time with its timezone).")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "Say when the work was done (a date and time with its timezone).")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(422, "The time the work was done needs its timezone.")
    if parsed > (now or datetime.now(timezone.utc)):
        raise HTTPException(422, "The time the work was done cannot be in the future.")
    return parsed.astimezone(timezone.utc).isoformat()


def payload_actual(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > MAX_PAYLOAD_KEYS:
        raise HTTPException(422, f"Recorded values must be at most {MAX_PAYLOAD_KEYS} simple fields.")
    out: Dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip() or len(key) > 40 or key.startswith("$") or "." in key:
            raise HTTPException(422, "Recorded values need short plain field names.")
        if key == "community_help":
            raise HTTPException(422, "That field name is reserved.")
        if isinstance(item, str):
            if len(item) > MAX_TEXT:
                raise HTTPException(422, f"Each recorded value is at most {MAX_TEXT} characters.")
        elif isinstance(item, bool) or item is None:
            pass
        elif isinstance(item, (int, float)):
            if item != item or item in (float("inf"), float("-inf")):
                raise HTTPException(422, "Recorded numbers must be finite.")
        else:
            raise HTTPException(422, "Recorded values must be text, numbers, yes/no or empty.")
        out[key] = item
    return out


def trim_board_task(task: Dict[str, Any], scope: Dict[str, Any]) -> Dict[str, Any]:
    """The member's view of a task: in-scope horses only, no staff notes."""
    out = dict(task)
    out.pop("notes", None)
    if scope.get("horse_ids") is not None:
        allowed = set(scope["horse_ids"])
        out["linked_horse_ids"] = [h for h in out.get("linked_horse_ids") or [] if h in allowed]
    return out


async def trainer_covers(db, barn_id: str, user: Dict[str, Any], horse_ids) -> bool:
    """Whether a reviewer may decide on these horses. Management covers the
    barn; a trainer covers the horses on their own roster."""
    from core import community_help as ch
    if (user or {}).get("role") != "trainer":
        return True
    roster: Set[str] = await ch.trainer_roster_horse_ids(db, barn_id, user.get("id"))
    return bool(set(horse_ids or []) & roster)


async def flag_withdrawn_reports(db, barn_id: str, user: Dict[str, Any], at: str) -> int:
    from core import community_help as ch
    result = await db[ch.REPORTS_COLLECTION].update_many(
        {"barn_id": barn_id, "reported_by_user_id": user.get("id"), "status": ch.REPORT_PENDING},
        {"$set": {"member_withdrawn_at": at, "updated_at": at}})
    return int(getattr(result, "modified_count", 0) or 0)


async def reporter_still_eligible(db, barn_id: str, report: Dict[str, Any]) -> Optional[str]:
    """None when the reporter may still have this report approved, else why not."""
    from core import community_help as ch
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    reporter = await db.users.find_one({"id": report.get("reported_by_user_id")},
                                       {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "barn_id": 1, "full_name": 1})
    if not reporter or not principal_is_current(reporter):
        return "The member who reported this no longer has an active account."
    scope = await ch.resolve_member_scope(db, barn_id, reporter)
    if not ch.scope_is_active(scope):
        return "The member who reported this has left community help."
    task = await db.tasks.find_one({"id": report.get("task_id"), "barn_id": barn_id}, {"_id": 0, "linked_horse_ids": 1})
    if task is not None and not ch.task_in_scope(scope, task):
        return "This task is no longer in the member's community help scope."
    return None
