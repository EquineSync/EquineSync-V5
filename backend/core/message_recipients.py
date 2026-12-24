"""Current horse-care contacts for the operational message composer.

QR099/100, MSG-R08--10: identity search does not grant contact authority.
This bounded mode uses current horse ownership/trainer links, management
responsibility and open assigned care work. Provider contacts keep their
separate entitlement/grant path. Search and explicit addressed sends run the
same resolver; no external channel or client-wide broadcast is activated.
"""
from __future__ import annotations

import hashlib
import json
import re
from fastapi import HTTPException
from core import barn_scope, minor_communication as minors, minor_contact_restrictions as restrictions
from core.communication_commands import require_active
from core.account_context import memberships_for_user_or_fallback
from core.horse_ledger_grants import is_removed_custodian
from core.horse_documents import owner_user_ids
from core.horse_scope import NOT_MERGED, horse_read_filter
from core.tenancy import resolve_barn_id

OPEN_TASK_STATES = ["scheduled", "due", "overdue", "in_progress"]
PERSON_FIELDS = {"_id": 0, "id": 1, "full_name": 1, "role": 1, "barn_id": 1,
                 "status": 1, "account_status": 1, "disabled": 1, "role_status": 1, "workspace": 1}


def ids(values):
    if isinstance(values, str):
        values = [values]
    return sorted({str(value) for value in values or [] if value})


async def current_facility_memberships(db, user, barn_id):
    memberships = await memberships_for_user_or_fallback(db, user)
    return [membership for membership in memberships
            if membership.get("account_type") == "facility"
            and (membership.get("barn_id") or membership.get("account_id")) == barn_id
            and membership.get("membership_status") == "active"
            and str(membership.get("role_status") or "active").lower() == "active"]


async def require_actor(db, user):
    require_active(user)
    barn_scope.require_barn_staff(user, "This communication context is unavailable.")
    current = await current_facility_memberships(db, user, resolve_barn_id(user))
    if not any(membership.get("role") == barn_scope.role_of(user) for membership in current):
        raise HTTPException(403, "This communication context is unavailable.")


async def rows(db, collection, query, projection=None, limit=500):
    return await db[collection].find(query, projection or {"_id": 0}).to_list(limit)


async def members(db, barn_id, *, named_ids, care_roles):
    """Resolve named current relationships and involved staff, never a directory."""
    roles = ids([*barn_scope.BARN_MANAGEMENT_ROLES, *care_roles])
    people = {str(row["id"]): row for row in await rows(db, "users", {
        "barn_id": barn_id, "$or": [{"id": {"$in": ids(named_ids)}}, {"role": {"$in": roles}}],
    }, PERSON_FIELDS) if row.get("id")}
    memberships = await rows(db, "account_memberships", {
        "membership_status": "active", "account_type": "facility", "role": {"$in": roles},
        "$or": [{"barn_id": barn_id}, {"account_id": barn_id}],
    })
    memberships += [row for row in await rows(db, "account_memberships", {
        "user_id": {"$in": ids(named_ids)}, "membership_status": "active", "account_type": "facility",
    }) if (row.get("barn_id") or row.get("account_id")) == barn_id]
    linked = {str(row["user_id"]): row for row in memberships if row.get("user_id")}
    if linked:
        for row in await rows(db, "users", {"id": {"$in": list(linked)}}, PERSON_FIELDS):
            people[str(row["id"])] = row
    active = {}
    for uid, row in people.items():
        try:
            require_active(row)
        except HTTPException:
            continue
        # Explicit membership rows, including revocations, take precedence
        # over a stale users.barn_id/role mirror. Use the canonical fallback
        # only when no rows exist (account_context owns that compatibility).
        current = await current_facility_memberships(db, row, barn_id)
        if not current:
            continue
        relevant = [membership for membership in current if membership.get("role") in roles]
        matching = next((membership for membership in relevant or current
                         if membership.get("role") == row.get("role")), None)
        membership = matching or (relevant or current)[0]
        active[uid] = {**row, "role": membership.get("role") or row.get("role")}
    return active


async def care_tasks(db, user, horse_id=None):
    query = {"barn_id": resolve_barn_id(user), "status": {"$in": OPEN_TASK_STATES}, "archived_at": {"$in": [None, ""]}, "deleted_at": {"$in": [None, ""]}}
    if horse_id:
        query["linked_horse_ids"] = horse_id
    return await rows(db, "tasks", query, {"_id": 0, "linked_horse_ids": 1, "assignee_user_id": 1, "assignee_role": 1})


async def authorized_horses(db, user, *, horse_id=None, search=None):
    await require_actor(db, user)
    query = horse_read_filter(user, {"archived_at": {"$in": [None, ""]}, "deleted_at": {"$in": [None, ""]}})
    role = barn_scope.role_of(user)
    if role == "trainer":
        query["$or"] = [{"trainer_id": user["id"]}, {"trainer_user_id": user["id"]}]
    elif not barn_scope.is_barn_management(user):
        tasks = await care_tasks(db, user)
        horse_ids = ids(hid for task in tasks
                        if task.get("assignee_user_id") == user["id"] or (
                            not task.get("assignee_user_id") and task.get("assignee_role") == role)
                        for hid in task.get("linked_horse_ids") or [])
        query["id"] = {"$in": horse_ids}
    if horse_id:
        permitted = query.get("id")
        if isinstance(permitted, dict) and horse_id not in permitted.get("$in", []):
            return [], False
        query["id"] = horse_id
    else:
        query.update(NOT_MERGED)   # the picker; a message already about a merged horse still finds its people
    if search and str(search).strip():
        query["name"] = {"$regex": re.escape(str(search).strip()[:80]), "$options": "i"}
    horses = await rows(db, "horses", query, limit=201)
    return horses[:200], len(horses) > 200


def person_view(row):
    return {"user_id": str(row["id"]), "name": row.get("full_name") or "Member", "role": row.get("role") or "member"}


async def preview_contact(db, user, person, relation, horse, *, minors_allowed=True):
    """``person`` as the sender may reach them now, or None. ``horse`` is None for a contact that is not about a horse
    (FF-14-R010 b: a lesson question and its answer), and the contact then names none."""
    target_id = str(person["id"])
    resolved = await minors.resolve_minor_recipients(db, barn_id=resolve_barn_id(user), user_ids=ids([target_id, user["id"]]))
    if await restrictions.find_violations(db, actor_user=user, resolved=resolved):
        return None
    recipients, _policy = minors.apply_recipient_list_rules([target_id, user["id"]], resolved)
    target_rule = next((item["rule"] for item in resolved if str(item.get("user_id")) == target_id), "direct")
    # Founder C47: a sender who may not message minors reaches this rider through their guardians only, so the
    # contact's recipients are the guardians and the minor is never named (the picker says so).
    through_guardian = not minors_allowed and target_rule != "direct"
    if through_guardian:
        recipients = [uid for uid in recipients if uid != target_id]
    guardian_ids = ids(g for item in resolved for g in item.get("guardian_user_ids") or [])
    if any(not item.get("guardian_user_ids") for item in resolved):
        return None
    recipient_rows = await rows(db, "users", {"id": {"$in": ids(recipients)}}, PERSON_FIELDS)
    active_rows = {}
    for row in recipient_rows:
        try:
            require_active(row)
        except HTTPException:
            continue
        active_rows[str(row["id"])] = row
    if set(recipients) - set(active_rows):
        return None
    # FF-28-R008 PR 2 (dormant, COMMS_FEATURES=contact_blocks): someone who has blocked the sender, as addressee or as a
    # required guardian copy, isn't offered, since the send would refuse them. Nothing is read while the switch is off.
    from core import contact_blocks
    if await contact_blocks.blocked_among(db, barn_id=resolve_barn_id(user), sender_id=user["id"],
                                          recipient_ids=recipients):
        return None
    doc = {"to_user_id": target_id, "participant_user_ids": ids(recipients),
           "guardian_user_ids": guardian_ids,
           "student_profile_ids": ids(item.get("student_profile_id") for item in resolved),
           "visibility": "staff_only", "subject": "Contact review", "body": "Contact review"}
    # These are read-only safeguarding evaluations; actual send repeats them.
    if (await minors.message_minor_communication_gate(db=db, actor_user=user, message=doc))["decision"] != "allow":
        return None
    if (await minors.message_guardian_minor_safeguarding_gate(db=db, actor_user=user, message=doc))["decision"] != "allow":
        return None
    contact = {**person_view(person), "relation": relation,
               **({"horse": {"id": horse["id"], "name": horse.get("name") or "Horse"}} if horse is not None else {}),
               "routing_rule": target_rule,
               "required_guardians": [person_view(active_rows[uid]) for uid in guardian_ids],
               "recipient_ids": ids(recipients), "guardian_user_ids": guardian_ids,
               "student_profile_ids": doc["student_profile_ids"]}
    from core.minor_sender_policy import in_effect   # call time: harnesses stub core modules
    if in_effect():
        contact["through_guardian"] = through_guardian       # the shape is main's while C47 is off
    return contact


async def recipient_scope(db, user, horse_id):
    horses, _truncated = await authorized_horses(db, user, horse_id=horse_id)
    horse = next((row for row in horses if row.get("id") == horse_id), None)
    if not horse:
        raise HTTPException(404, "This communication context is unavailable.")
    return await scope_for_horse(db, user, horse)


async def scope_for_horse(db, user, horse, *, include_owners=True):
    """The current contacts of a horse the caller already may write about."""
    horse_id = horse["id"]
    relations = {uid: "owner" for uid in owner_user_ids(horse)} if include_owners else {}
    for uid in ids([horse.get("trainer_id"), horse.get("trainer_user_id")]):
        relations.setdefault(uid, "trainer")
    tasks = await care_tasks(db, user, horse_id)
    named_ids = ids([*relations, *(task.get("assignee_user_id") for task in tasks)])
    care_roles = ids(task.get("assignee_role") for task in tasks if not task.get("assignee_user_id"))
    people = await members(db, resolve_barn_id(user), named_ids=named_ids, care_roles=care_roles)
    people = {uid: person for uid, person in people.items() if not is_removed_custodian({"id": uid}, horse)}
    for uid, person in people.items():
        if barn_scope.is_barn_management(person):
            relations.setdefault(uid, "barn_management")
    for task in tasks:
        if task.get("assignee_user_id"):
            relations.setdefault(str(task["assignee_user_id"]), "assigned_care_staff")
        elif task.get("assignee_role"):
            for uid, person in people.items():
                if person.get("role") == task["assignee_role"]:
                    relations.setdefault(uid, "assigned_care_staff")
    from core.minor_sender_policy import may_message_minors   # call time: harnesses stub core modules
    minors_allowed = await may_message_minors(db, resolve_barn_id(user), user)
    contacts = []
    for uid, relation in sorted(relations.items()):
        if uid == str(user["id"]) or uid not in people:
            continue
        # Current employment alone is not involvement with this horse.
        person = people[uid]
        if relation == "trainer" and barn_scope.role_of(person) != "trainer":
            continue
        if relation not in {"owner", "trainer", "barn_management"} and not barn_scope.is_barn_staff(person):
            continue
        contact = await preview_contact(db, user, person, relation, horse, minors_allowed=minors_allowed)
        if contact:
            contacts.append(contact)
    contacts.sort(key=lambda item: (item["name"].lower(), item["user_id"]))
    public_horse = {"id": horse["id"], "name": horse.get("name") or "Horse", "barn_id": resolve_barn_id(user)}
    version = hashlib.sha256(json.dumps([user["id"], user.get("role"), public_horse, contacts], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"horse": public_horse, "contacts": contacts, "context_version": version}


async def prepare_addressed_message(db, user, body):
    """Revalidate the new horse-care mode; legacy unaddressed flows stay separate."""
    if not body.get("horse_id"):
        return body
    return address_to_scope(body, user, await recipient_scope(db, user, str(body["horse_id"])))


def address_to_scope(body, user, scope):
    """The people chosen, as the message will name them. Refuses a choice the scope no longer holds."""
    if body.get("recipient_context_version") != scope["context_version"]:
        raise HTTPException(409, "Care contacts changed. Review the current recipients before sending; your draft remains held.")
    selected = ids(body.get("selected_recipient_ids"))
    contacts = {item["user_id"]: item for item in scope["contacts"]}
    if not selected or set(selected) - set(contacts):
        raise HTTPException(409, "A selected care contact is unavailable. Review the recipients; your draft remains held.")
    chosen = [contacts[uid] for uid in selected]
    participants = ids(uid for contact in chosen for uid in contact["recipient_ids"])
    guardians = ids(uid for contact in chosen for uid in contact["guardian_user_ids"])
    students = ids(uid for contact in chosen for uid in contact["student_profile_ids"])
    to_ids = [uid for uid in participants if uid != str(user["id"])]
    if not to_ids:
        raise HTTPException(409, "No other eligible recipient is available. Review the recipients; your draft remains held.")
    doc = {key: value for key, value in body.items() if key not in {"selected_recipient_ids", "recipient_context_version"}}
    doc.update({"horse_name": scope["horse"]["name"], "to_role": None,
                # Keep an explicit addressee even for a multi-person thread: the
                # existing inbox visibility treats a null addressee as a notice.
                "to_user_id": to_ids[0],
                "participant_user_ids": participants, "guardian_user_ids": guardians,
                "student_profile_id": None, "student_profile_ids": students})
    return doc


def public_scope(scope):
    private = {"recipient_ids", "guardian_user_ids", "student_profile_ids"}
    return {**scope, "contacts": [{key: value for key, value in item.items() if key not in private} for item in scope["contacts"]]}
