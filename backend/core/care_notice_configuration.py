"""Care reminders, help requests and escalations in one table (FF-21-R007).

Each row names a trigger, who receives it, the channels it uses, whether it
can fire for this barn right now and whether it runs automatically, what
controls that, how quiet hours treat it, what acknowledgement means for it,
and who owns it. Rows are of four kinds and are never merged: a due reminder,
a help request, a required escalation, and a status notice (a record of
something that already happened).

The table is built from the notices that exist today. It invents no new
cadence or channel: there is no due-time reminder for barn tasks, staff
"Need help" is off until a barn manager turns it on, and SMS is used by none of these. Missing
configuration (for example, no barn manager to receive an escalation, or an
automatic run that is off) is listed on the row instead of being treated as
delivered.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

from core.community_help import ALERTS_COLLECTION, ALERT_OPEN, ESCALATION_ROLES

DUE_REMINDER = "due_reminder"
HELP_REQUEST = "help_request"
REQUIRED_ESCALATION = "required_escalation"
STATUS_NOTICE = "status_notice"
KINDS = (DUE_REMINDER, HELP_REQUEST, REQUIRED_ESCALATION, STATUS_NOTICE)
INBOX_QUIET = "Inbox notices are never held; quiet hours do not apply."
NO_MANAGER = "No barn admin or manager exists to receive it"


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
            "Not available. Today's Tasks lists what is due; no reminder cadence is defined.",
            "Not applicable", "Not applicable", "Care"),
    Trigger("provider_care_reminder", DUE_REMINDER, "Provider care reminder",
            "A provider's care schedule comes due",
            "The horse's owner (email passes the minor-safety delivery check, which can redirect or hold it)",
            ("inbox", "email"),
            "The provider's own schedule; DISABLE_CARE_REMINDERS for the environment; each owner can mute "
            "a schedule. The barn does not control these.",
            "Not held by quiet hours", "Not required", "Provider"),
    Trigger("staff_need_help", HELP_REQUEST, "Staff Need Help",
            "A staff member asks for help with a care task or exception",
            "The current admins, managers or trainers a barn manager names", ("inbox",),
            "Off until a barn manager turns it on and names recipients (and CARE_NEED_HELP_ENABLED for the "
            "environment). Direct phone or in-person contact can be recorded either way.",
            INBOX_QUIET, "Tracked: a request stays unacknowledged until a recipient acknowledges it; "
            "sending is not a response", "Care"),
    Trigger("community_help_alert", HELP_REQUEST, "Community help alert",
            "A community helper reports an injury, issue or work order",
            "The horse's assigned trainer, or the barn admin and managers when none", ("inbox",),
            "The barn's community help switch or a trainer's own program switch",
            INBOX_QUIET, "Required: the alert stays open until acknowledged", "Care"),
    Trigger("community_help_escalation", REQUIRED_ESCALATION, "Unacknowledged community alert",
            "A community help alert is still open after 24 hours", "The barn admin and managers", ("inbox",),
            "Any open alert escalates, even after the program is switched off. Automatic only when "
            "DISABLE_COMMUNITY_HELP_ESCALATION is unset; otherwise only a manager's manual run escalates",
            INBOX_QUIET, "Inherits the alert's acknowledgement", "Care"),
    Trigger("missed_care", REQUIRED_ESCALATION, "Missed care",
            "A care task's window closes without an outcome", "The barn admin and managers", ("inbox",),
            "The task materializer loop (automatic when DISABLE_TASK_MATERIALIZER is unset), or a "
            "manager's manual sweep",
            INBOX_QUIET, "Tracked: each miss stays open until acknowledged with a reason and action; "
            "nothing escalates an unacknowledged miss", "Care"),
    Trigger("incident_escalation", REQUIRED_ESCALATION, "Incident escalation",
            "Staff escalate an incident", "The barn admin and managers, except the person escalating",
            ("inbox",), "Always available to staff with incident escalation rights",
            INBOX_QUIET, "Not tracked: an inbox notice is not proof someone responded", "Care"),
    Trigger("task_status_notices", STATUS_NOTICE, "Care task status notices",
            "A care task is created, reassigned, completed, skipped or voided",
            "The barn admin and managers (never the person acting), and horse owners for medication, farrier, "
            "vet, rehab and feed tasks, each by their own notice preferences", ("inbox", "email"),
            "The notification dispatcher (DISABLE_NOTIFICATIONS unset) and each person's preferences. By "
            "default, email goes only for a skipped or voided medication task",
            "Non-critical emails wait until quiet hours end; the inbox is never held",
            "Not required", "Care with Communications"),
    Trigger("community_help_review_notices", STATUS_NOTICE, "Community help review notices",
            "A community report is submitted, appealed, approved, rejected or superseded, or an alert is "
            "acknowledged", "Reviewers for submissions and appeals; the reporting member for decisions",
            ("inbox",), "Runs with community help", INBOX_QUIET, "Not required", "Care"),
    Trigger("group_visit_notices", STATUS_NOTICE, "Group provider visit notices",
            "Barn management opens sign-up for a group provider visit, or an owner signs a horse up after its "
            "deadline",
            "The owner side of each horse on the roster when sign-up opens (a minor owner's standing guardians, "
            "never the minor); the barn admin and managers (never the person acting) for a late sign-up",
            ("inbox",), "Runs with group visits (CARE_GROUP_VISITS_ENABLED for the environment). Notices about "
            "the visit itself (planned, rescheduled, cancelled, declined) come from Providers",
            INBOX_QUIET, "Not required. A delivered notice never means the provider has accepted", "Care"),
    Trigger("instruction_review_notices", STATUS_NOTICE, "Changed care instruction to review",
            "A material change to a horse's care instructions (care plan, care profile or stall rest)",
            "Each current staff member on the horse's open tasks due in the next 7 days, never the person who "
            "made the change", ("inbox",),
            "Runs with instruction reviews (CARE_INSTRUCTION_REVIEWS_ENABLED for the environment)",
            INBOX_QUIET, "The worker reviews that version; a shift handoff or task completion never counts. Until "
            "then an urgent version holds that worker's \"done\" on the horse's tasks",
            "Care"),
    Trigger("urgent_instruction_change", REQUIRED_ESCALATION, "Urgent care instruction change",
            "A change its editor marks urgent", "The barn's current owner, admin and managers, except the person making "
            "it",
            ("inbox",), "Runs with instruction reviews (CARE_INSTRUCTION_REVIEWS_ENABLED); SMS is not available "
            "(FD-53 is not active)",
            INBOX_QUIET, "Not tracked: an inbox notice is not proof someone responded", "Care"),
)


def _off(env: Mapping[str, str], flag: str) -> bool:
    # Read exactly as core/lifespan.py reads its DISABLE_* flags.
    return env.get(flag, "").lower() in ("1", "true", "yes")


async def configuration(db, *, barn_id: str, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """The table for one barn, with live state and missing configuration."""
    env = os.environ if env is None else env
    from core import care_help
    from core import community_help as ch
    from core.barn_clock import barn_settings, quiet_hours_state

    managers = await db.users.count_documents({"barn_id": barn_id, "role": {"$in": sorted(ESCALATION_ROLES)}})
    facility = await ch.facility_settings(db, barn_id)
    trainer_programs = await ch.enabled_trainer_programs(db, barn_id)
    community_on = bool(facility.get("enabled")) or bool(trainer_programs)
    open_alerts = await db[ALERTS_COLLECTION].count_documents({"barn_id": barn_id, "status": ALERT_OPEN})
    escalation_live = community_on or open_alerts > 0
    materializer_auto = not _off(env, "DISABLE_TASK_MATERIALIZER")
    escalation_auto = not _off(env, "DISABLE_COMMUNITY_HELP_ESCALATION")
    manual_only = "Automatic run is off here; only a manual run notifies"
    need_help = await care_help.status(db, barn_id)
    from core import care_group_visits
    group_visits_on = care_group_visits.enabled(env)
    from core import care_instruction_reviews
    reviews_on = care_instruction_reviews.enabled(env)
    need_help_on = bool(need_help.get("need_help_enabled")) and care_help.enabled(env)
    need_help_missing = list(need_help["missing_configuration"]) if need_help_on else []
    if need_help.get("need_help_enabled") and not care_help.enabled(env):
        need_help_missing = ["Turned on for the barn, but Need Help is not enabled in this environment"]

    def needs_manager(live: bool) -> List[str]:
        return [NO_MANAGER] if live and not managers else []

    # (enabled, automatic, missing configuration). `enabled` means it can fire
    # for this barn; `automatic` says whether anything fires without a person.
    state: Dict[str, Tuple[bool, Optional[bool], List[str]]] = {
        "task_due_reminder": (False, None, []),
        "provider_care_reminder": (not _off(env, "DISABLE_CARE_REMINDERS"),
                                   not _off(env, "DISABLE_CARE_REMINDERS"), []),
        "staff_need_help": (need_help_on, None, need_help_missing),
        "community_help_alert": (community_on, None,
                                 ["No barn admin or manager: alerts for a horse without an assigned trainer "
                                  "reach nobody"] if community_on and not managers else []),
        "community_help_escalation": (escalation_live, escalation_auto,
                                      needs_manager(escalation_live)
                                      + ([manual_only] if escalation_live and not escalation_auto else [])),
        "missed_care": (True, materializer_auto,
                        needs_manager(True) + ([] if materializer_auto else [manual_only])),
        "incident_escalation": (True, None,
                                needs_manager(True)
                                + (["Only one barn admin or manager: if they escalate, nobody else is told"]
                                   if managers == 1 else [])),
        "task_status_notices": (not _off(env, "DISABLE_NOTIFICATIONS"), not _off(env, "DISABLE_NOTIFICATIONS"),
                                []),
        "community_help_review_notices": (community_on, None, []),
        "group_visit_notices": (group_visits_on, None, needs_manager(group_visits_on)),
        "instruction_review_notices": (reviews_on, None, []),
        "urgent_instruction_change": (reviews_on, None, needs_manager(reviews_on)),
    }
    rows = []
    for trigger in TRIGGERS:
        enabled, automatic, missing = state[trigger.id]
        rows.append({"id": trigger.id, "kind": trigger.kind, "label": trigger.label, "trigger": trigger.trigger,
                     "recipient": trigger.recipient, "channels": list(trigger.channels), "enabled": enabled,
                     "automatic": automatic, "controlled_by": trigger.controlled_by,
                     "quiet_hours": trigger.quiet_hours, "acknowledgement": trigger.acknowledgement,
                     "accountable_owner": trigger.accountable_owner, "missing_configuration": missing})
    quiet = quiet_hours_state(await barn_settings(db, barn_id))
    holds = bool(quiet.get("start"))  # enabled but invalid or empty windows hold nothing
    return {"barn_id": barn_id, "sms_used": False,
            "quiet_hours": {"enabled": holds, "start": quiet.get("start"), "end": quiet.get("end"),
                            "timezone": quiet.get("timezone"),
                            "applies_to": "Non-critical task-event emails. The inbox is never held."},
            "triggers": rows}
