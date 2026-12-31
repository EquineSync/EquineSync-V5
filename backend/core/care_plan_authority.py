"""Who may change a horse's care-plan turnout and living-location fields (FF-08-R002).

QR-094, accepted by the founder 7 Oct 2026 (Question_Review_Log QR-094): only barn managers, barn owners, trainers, or someone one of them designates decide a horse's
turnout group or turnout location, including a pasture-boarded horse's living pasture or drylot; staff, owners and
helpers who carry out the plan may view it and ask for a change without becoming instruction editors.

core.turnout_plans owns that rule (Facilities, FF-18-R004, behind FACILITY_FEATURES=turnout_plans). The Care
Ledger applies the same authority to its own plan fields: admin and barn_manager edit the whole care profile as
before; anyone else with plan authority for the horse may change PLAN_FIELDS and nothing else. With the switch off
nothing changes.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

PLAN_FIELDS: Dict[str, frozenset] = {
    "turnout": frozenset({"turnout_group", "pasture_paddock_assignment"}),
}
# Open for the founder: whether a horse's barn stall is a "living location" under QR-094 (its text names the turnout
# group and turnout location, "including a pasture-boarded horse's living pasture or drylot"; Facilities' stall map
# treats housing in a stall as one). Until answered, stall_bedding.stall_number stays with admin and barn_manager.
OPEN_PLAN_FIELDS: Dict[str, frozenset] = {"stall_bedding": frozenset({"stall_number"})}
MUTATORS = frozenset({"admin", "barn_manager"})  # horse_ledger._require_mutator


def is_mutator(user: Dict[str, Any]) -> bool:
    return str((user or {}).get("role") or "").strip().lower() in MUTATORS


async def plan_editor(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Plan authority for this horse held by someone who is not a mutator: barn owners and managers barn-wide, a
    trainer for their roster, a designee within their designator's scope (core.turnout_plans.authority)."""
    from core import barn_scope, turnout_plans  # read when used: harnesses stub core modules
    if is_mutator(user) or not turnout_plans.enabled():
        return False
    from core import turnout_approvals
    if turnout_approvals.enabled():  # C72: a trainer's or designee's turnout change is a request the owner approves
        return False
    # Plan authority, a designation included, is held by barn staff now: someone whose role has since become an
    # owner or helper carries out the plan and does not edit it (QR-094), whatever designation was left behind.
    if not barn_scope.is_barn_staff(user):
        return False
    auth = await turnout_plans.authority(db, horse.get("barn_id"), user)
    return bool(auth) and (auth["scope"] == "barn" or horse.get("id") in auth["horse_ids"])


def changed_outside_plan(updates: Dict[str, Dict[str, Any]], existing: Dict[str, Any]) -> list:
    """Fields outside PLAN_FIELDS this write would change. A section editor sends the whole section, so a field sent
    with the value it already has is not a change."""
    def current(s, k):
        section = (existing or {}).get(s)
        return section.get(k) if isinstance(section, dict) else None
    return sorted(f"{s}.{k}" for s, body in updates.items() for k, v in (body or {}).items()
                  if k not in PLAN_FIELDS.get(s, ()) and v != current(s, k))


def only_plan_fields(updates: Dict[str, Dict[str, Any]], existing: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The plan fields this write changes, by section: a plan field sent with the value it already has is not a
    change, so it is neither written nor recorded (QR-094 keeps the actual location history true). Sections left with
    none are dropped."""
    def current(s, k):
        section = (existing or {}).get(s)
        return section.get(k) if isinstance(section, dict) else None
    out = {s: {k: v for k, v in (body or {}).items() if k in PLAN_FIELDS.get(s, ()) and v != current(s, k)}
           for s, body in updates.items()}
    return {s: body for s, body in out.items() if body}


def plan_write(updates: Dict[str, Dict[str, Any]], existing: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """A plan editor's write, checked: refused (403 plan_fields_only) if it changes anything outside the plan fields,
    422 if it changes no plan field; otherwise the plan fields it changes. Shared by the routes and the editor
    commands' preflight, so a refused draft is rejected before its command is claimed."""
    from fastapi import HTTPException
    other = changed_outside_plan(updates, existing)
    if other:
        raise HTTPException(403, {"code": "plan_fields_only", "message": (
            "You can change this horse's turnout group and turnout location. "
            f"Ask a barn manager to change the rest: {', '.join(other)}.")})
    kept = only_plan_fields(updates, existing)
    if not kept:
        raise HTTPException(422, "No turnout group or turnout location change to record.")
    return kept


# FF-09-R004 PR 2 (CQ8, #1700 7118287276): a turnout task's or template's own plan, the payload keys the Turnout page
# shows as the plan, is changed under this module's authority alone. Behind CARE_TURNOUT_EXCEPTIONS_ENABLED.
TURNOUT_TASK_CATEGORIES = frozenset({"turnout_out", "turnout_in"})
TURNOUT_TASK_PLAN_KEYS = ("paddock", "group", "gear", "bring_in_instruction")
# Approved for the card (#2339 8067061617): a turnout task can link one horse, several or none, and which go is part of
# its plan (8061616819).
TURNOUT_TASK_REFUSAL = ("Only someone who decides turnout can change this task's horses, destination, group, gear or "
                        "bring-in instruction. You can still record what happened.")


def turnout_plan(category: Optional[str], payload: Any) -> Dict[str, Any]:
    """The planned keys a turnout task's or template's payload holds, as sent; nothing for any other category."""
    if category not in TURNOUT_TASK_CATEGORIES or not isinstance(payload, Mapping):
        return {}
    return {k: payload[k] for k in TURNOUT_TASK_PLAN_KEYS if k in payload}


def turnout_plan_changes(category: Optional[str], payload: Any, previous_category: Optional[str] = None,
                         previous: Any = None, horses: Optional[Iterable[str]] = None,
                         previous_horses: Optional[Iterable[str]] = None) -> List[str]:
    """The planned keys this write changes (#1700 8055598049): a key sent with another value than the stored one,
    an explicit null or empty value included. A key left out is never a change; keep_turnout_plan keeps it. Leaving
    the turnout categories takes the stored plan away, so each stored key is changed. Once a plan is stored, which
    horses go is part of it (8061616819): another set of linked horses is "horses"; another order is not."""
    before = turnout_plan(previous_category, previous)
    if category not in TURNOUT_TASK_CATEGORIES:
        return [k for k in TURNOUT_TASK_PLAN_KEYS if k in before]
    sent = turnout_plan(category, payload)
    changed = [k for k in TURNOUT_TASK_PLAN_KEYS if k in sent and sent[k] != before.get(k)]
    if before and horses is not None and previous_horses is not None and set(horses) != set(previous_horses):
        changed.append("horses")
    return changed


def keep_turnout_plan(category: Optional[str], payload: Any, previous_category: Optional[str] = None,
                      previous: Any = None) -> Any:
    """The payload to store: a planned key it leaves out keeps the stored value, so neither a writer without
    authority nor an older app that never sends the plan erases it (#1700 8055598049)."""
    if category not in TURNOUT_TASK_CATEGORIES or not isinstance(payload, Mapping):
        return payload
    kept = {k: v for k, v in turnout_plan(previous_category, previous).items() if k not in payload}
    return {**payload, **kept} if kept else payload


async def may_change_turnout_plan(db, user: Dict[str, Any], barn_id: Optional[str], horse_ids: Iterable[str]) -> bool:
    """Barn management (the mutators), or plan authority for every horse the task links. A task linking no horse
    needs barn-wide authority: plan_editor admits no horse id there but a barn-wide one."""
    if is_mutator(user):
        return True
    horses = [{"id": h, "barn_id": barn_id} for h in dict.fromkeys(horse_ids or ()) if h]
    for horse in horses or [{"id": None, "barn_id": barn_id}]:
        if not await plan_editor(db, user, horse):
            return False
    return True


async def check_turnout_task_plan(db, user: Dict[str, Any], *, barn_id: Optional[str], horse_ids: Iterable[str],
                                  category: Optional[str], payload: Any, previous_category: Optional[str] = None,
                                  previous: Any = None, horses: Optional[Iterable[str]] = None,
                                  previous_horses: Optional[Iterable[str]] = None) -> Any:
    """The payload a task or template write stores, with its turnout plan kept where the write leaves it out.
    Refused (403 turnout_plan_authority, the sentence in detail beside the code) when it changes the plan without
    the authority above. Recording what happened writes payload_actual, never the plan, so it is not checked here.
    With the switch off, the payload is returned as sent."""
    from core import turnout_exceptions
    if not turnout_exceptions.enabled():
        return payload
    changed = turnout_plan_changes(category, payload, previous_category, previous, horses, previous_horses)
    if changed and not await may_change_turnout_plan(db, user, barn_id, horse_ids):
        from fastapi import HTTPException
        raise HTTPException(403, {"code": "turnout_plan_authority", "message": TURNOUT_TASK_REFUSAL,
                                  "fields": changed})
    return keep_turnout_plan(category, payload, previous_category, previous)


def field_sets(updates: Dict[str, Dict[str, Any]], existing: Dict[str, Any]) -> Dict[str, Any]:
    """$set entries for these field updates: by field path where the stored section is an object, so the rest of it
    stays; the whole section where it is missing in a way a path cannot reach (stored as null or not an object)."""
    out: Dict[str, Any] = {}
    for s, body in updates.items():
        section = (existing or {}).get(s)
        if s in (existing or {}) and not isinstance(section, dict):
            out[s] = dict(body)
        else:
            out.update({f"{s}.{k}": v for k, v in body.items()})
    return out
