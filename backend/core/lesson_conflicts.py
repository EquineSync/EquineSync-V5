"""Recheck a proposed lesson time (FF-15-R009): guardian rules, arena bookings and recorded participants.

One rule for every path that moves a lesson to a proposed local date and time:
the scheduling proposal's review context, the AI-proposed apply path (FF-38-R007,
package T4), and the manual reschedule route when Training adopts it. It has no
AI dependencies and writes nothing.

* Guardian rules: the lesson's students (resolved by the caller, who knows the
  rider and student-profile rules) through the lesson-ready workflow gate.
* Arena: the proposed booking against the barn's arena schedule blocks, leaving out the
  lesson's own booking at its current time (a block whose ``data.lesson_id`` is this lesson
  and whose ``data.lesson_start`` is its current start, the link core/lesson_arena reads),
  so a lesson never conflicts with itself. A booking linked at another start still counts.
* Participants: recorded trainer, horse and rider conflicts
  (core/schedule_participant_availability; unknown is never clear).

``blockers`` lists every reason the time may not be applied as it stands;
``version_material`` is what the decision rests on, so a caller can bind a
review to it and detect any change before acting.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

from core.tenancy import barn_filter, resolve_barn_id

ARENA_ROW_LIMIT = 1000
GUARDIAN = "guardian_agreement_required"
ARENA = "arena_agreement_required"


def _own_booking(row: Dict[str, Any], lesson: Dict[str, Any]) -> bool:
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    return (isinstance(data.get("lesson_id"), str) and data["lesson_id"] == lesson.get("id")
            and bool(data.get("lesson_start")) and data.get("lesson_start") == lesson.get("start_time"))


async def recheck(db, actor: Dict[str, Any], lesson: Dict[str, Any], arena_data: Dict[str, Any], *,
                  students: List[Dict[str, Any]], scope_reference: str, policy_version: str, action: str) -> Dict[str, Any]:
    from core import schedule_participant_availability as participant_availability
    from core.minor_safety import (DECISION_ALLOW, WORKFLOW_LESSON_READY, guardian_minor_workflow_gate,
                                   load_guardian_minor_authority_rows)
    from routes.backlog import _classify_arena_conflicts

    barn_id = resolve_barn_id(actor)
    links, consents = await load_guardian_minor_authority_rows(
        db, barn_id=barn_id, student_profile_ids=[s.get("id") for s in students], workflow=WORKFLOW_LESSON_READY)
    gate = guardian_minor_workflow_gate(workflow=WORKFLOW_LESSON_READY, students=students, guardian_links=links,
                                        workflow_consents=consents, barn_id=barn_id, scope_reference=scope_reference,
                                        policy_version=policy_version, action=action)
    rows = await db.arena_schedule_blocks.find(barn_filter(actor), {"_id": 0}).sort("id", 1).limit(ARENA_ROW_LIMIT + 1).to_list(ARENA_ROW_LIMIT + 1)
    if len(rows) > ARENA_ROW_LIMIT:
        raise HTTPException(409, "Arena review exceeds its safe bound. Review the arena schedule manually.")
    arena = _classify_arena_conflicts(arena_data, [row for row in rows if not _own_booking(row, lesson)])
    participants = await participant_availability.assess(db, actor, lesson, arena_data)
    blocked = []
    if gate["decision"] != DECISION_ALLOW:
        blocked.append(GUARDIAN)
    if arena["requires_review"]:
        blocked.append(ARENA)
    blocked.extend(participants["view"]["blockers"])
    return {"version_material": {"students": students,
                                 "links": sorted(links, key=lambda r: str(r.get("id"))),
                                 "consents": sorted(consents, key=lambda r: str(r.get("id"))), "arena_rows": rows,
                                 "participants": participants["version_material"]},
            "guardian": {"decision": gate["decision"], "public_code": gate.get("public_code"), "change_agreement_approved": False},
            "arena": {"state": arena["state"], "conflict_count": len(arena["overlaps"]), "requires_review": arena["requires_review"]},
            "participants": participants["view"],
            "blockers": blocked}
