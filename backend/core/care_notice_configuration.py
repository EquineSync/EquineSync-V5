"""Care reminders, help requests and escalations in one table (FF-21-R007).

Each row names a trigger, who receives it, the channels it uses, whether it
is on for this barn right now and what controls that, how quiet hours treat
it, whether anyone must acknowledge it, and who owns it. Rows are of three
kinds and are never merged: a due reminder, a help request and a required
escalation.

The table is built from the triggers that exist today. It invents no new
cadence or channel: there is no due-time reminder for barn tasks, staff
"Need help" is off, and SMS is used by none of these. Missing configuration
(for example, no barn manager to receive an escalation) is listed on the row
instead of being treated as delivered.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

DUE_REMINDER = "due_reminder"
HELP_REQUEST = "help_request"
REQUIRED_ESCALATION = "required_escalation"
KINDS = (DUE_REMINDER, HELP_REQUEST, REQUIRED_ESCALATION)
MANAGER_ROLES = ("admin", "barn_manager")
INBOX_QUIET = "Inbox notices are never held; quiet hours do not apply."


@dataclass(frozen=True)
class Trigger:
    id: str
    kind: str
    label: str
    trigger: str
    recipient: str
    channels: Tuple[str, ...]
    controlled_by: str
    quiet_hours: str
    acknowledgement: str
    accountable_owner: str


TRIGGERS: Tuple[Trigger, ...] = (
    Trigger("task_due_reminder", DUE_REMINDER, "Care task due reminder",
            "A care task reaches its due time", "Nobody: no due reminder is sent", (),
            "Not available. Today lists what is due; no reminder cadence is defined.",
            "Not applicable", "Not applicable", "Care"),
    Trigger("provider_care_reminder", DUE_REMINDER, "Provider care reminder",
            "A provider's care schedule comes due", "The horse's owner", ("inbox", "email"),
            "DISABLE_CARE_REMINDERS for the environment; each owner can mute a schedule",
            "Not held by quiet hours", "Not required", "Provider"),
    Trigger("staff_need_help", HELP_REQUEST, "Staff Need help",
            "A staff member asks for help with a care task", "Not configured", (),
            "Off. A barn manager must turn it on before anyone can ask.",
            "Not applicable", "Not applicable", "Care"),
    Trigger("community_help_alert", HELP_REQUEST, "Community help alert",
            "A community helper reports an injury, issue or work order",
            "The horse's assigned trainer, or the barn admin and managers when none", ("inbox",),
            "The barn's community help switch or a trainer's own program switch",
            INBOX_QUIET, "Required: the alert stays open until acknowledged", "Care"),
    Trigger("community_help_escalation", REQUIRED_ESCALATION, "Unacknowledged community alert",
            "A community help alert is still open after 24 hours", "The barn admin and managers", ("inbox",),
            "Runs with community help alerts. Automatic only when DISABLE_COMMUNITY_HELP_ESCALATION is "
            "unset; otherwise only the manual pass escalates",
            INBOX_QUIET, "Inherits the alert's acknowledgement", "Care"),
    Trigger("missed_care", REQUIRED_ESCALATION, "Missed care",
            "A care task's window closes without an outcome", "The barn admin and managers", ("inbox",),
            "The task materializer loop (DISABLE_TASK_MATERIALIZER unset), or a manager's manual sweep",
            INBOX_QUIET, "Required: each miss is acknowledged with a reason and action", "Care"),
    Trigger("incident_escalation", REQUIRED_ESCALATION, "Incident escalation",
            "Staff escalate an incident", "The barn admin and managers", ("inbox",),
            "Always available to staff with incident escalation rights",
            INBOX_QUIET, "Not tracked: an inbox notice is not proof someone responded", "Care"),
)


def _off(env: Mapping[str, str], flag: str) -> bool:
    return (env.get(flag) or "").strip().lower() in ("1", "true", "yes")


async def configuration(db, *, barn_id: str, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """The table for one barn, with live enabled state and missing configuration."""
    env = os.environ if env is None else env
    from core import community_help as ch
    from core.barn_clock import barn_settings, quiet_hours_state

    managers = await db.users.count_documents({"barn_id": barn_id, "role": {"$in": list(MANAGER_ROLES)}})
    facility = await ch.facility_settings(db, barn_id)
    trainer_programs = await ch.enabled_trainer_programs(db, barn_id)
    community_on = bool(facility.get("enabled")) or bool(trainer_programs)
    no_manager = "No barn admin or manager exists to receive it"

    state: Dict[str, Tuple[bool, List[str]]] = {
        "task_due_reminder": (False, []),
        "provider_care_reminder": (not _off(env, "DISABLE_CARE_REMINDERS"), []),
        "staff_need_help": (False, []),
        "community_help_alert": (community_on, [no_manager] if community_on and not managers else []),
        "community_help_escalation": (community_on, [no_manager] if community_on and not managers else []),
        "missed_care": (True, [no_manager] if not managers else []),
        "incident_escalation": (True, [no_manager] if not managers else []),
    }
    rows = []
    for trigger in TRIGGERS:
        enabled, missing = state[trigger.id]
        row = {"id": trigger.id, "kind": trigger.kind, "label": trigger.label, "trigger": trigger.trigger,
               "recipient": trigger.recipient, "channels": list(trigger.channels), "enabled": enabled,
               "controlled_by": trigger.controlled_by, "quiet_hours": trigger.quiet_hours,
               "acknowledgement": trigger.acknowledgement, "accountable_owner": trigger.accountable_owner,
               "missing_configuration": missing}
        if trigger.id == "missed_care" and _off(env, "DISABLE_TASK_MATERIALIZER"):
            row["controlled_by"] += ". The automatic sweep is off here; only the manual sweep runs"
        if trigger.id == "community_help_escalation" and community_on and _off(env, "DISABLE_COMMUNITY_HELP_ESCALATION"):
            row["controlled_by"] += ". Automatic escalation is off here"
        rows.append(row)
    quiet = quiet_hours_state(await barn_settings(db, barn_id))
    return {"barn_id": barn_id, "sms_used": False,
            "quiet_hours": {"enabled": bool(quiet.get("enabled")), "start": quiet.get("start"),
                            "end": quiet.get("end"), "timezone": quiet.get("timezone"),
                            "applies_to": "Task-event emails that are not critical. The inbox is never held."},
            "triggers": rows}
