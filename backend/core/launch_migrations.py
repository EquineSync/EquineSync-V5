"""core/launch_migrations.py — the launch-scope migrations and backfills (FD-02, FD-25).

Founder decisions FD-2026-09-09-02 and -25 (docs/FOUNDER_DECISIONS_2026-09-09.md):
every migration and backfill category RF18 listed is launch scope, sized by
production row counts, and the canonical systems supersede their feature-
module duplicates. The categories, each a function here:

1. ``staff_task_assignments`` -> Task Engine (``tasks`` + ``task_events``).
2. ``supply_inventory_items`` -> Inventory (``inventory``).
3. ``owner_media_updates`` -> Owner Updates (``owner_updates``).
4. Name-only staff rows -> stable staff ids (``staff_shifts``,
   ``staff_task_assignments``, ``shift_handoff_reports``,
   ``time_clock_entries``; RF8's identity fields).
5. Leasee access: sized here, built by FD-08 (the leasee grant model).
6. Limited-trial enforcement: stamps ``limited_trial_expires_at`` on the
   accounts the rule covers (core/limited_trial.py enforces it).

Every function is idempotent and additive: a legacy row is migrated once
(it carries ``migrated_to``), the canonical row records its legacy source,
and nothing is deleted. Legacy rows are archived after migration so the
superseded surfaces stop showing them; unresolved rows (a horse name that
matches nothing, a staff name that matches two people) are left untouched
and listed for the founder. ``dry_run=True`` counts and lists without
writing.

The mongosh script scripts/launch_migration_sizing_audit.js counts the
same categories read-only against production; backend/scripts/
launch_migrations.py runs these functions with ``--apply``.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import audit
from core import limited_trial
from core.permissions import STAFF_ROLES
from core.tenancy import PRIMARY_BARN_ID

TENANT_ID = "default"  # task engine tenant alias for the primary barn

# FD-25: the launch-migration runner records its verification signals here
# on an applied run, so the code they gate (the payroll staff-name filter in
# routes/backlog.py) reads a persisted, audited verification rather than a
# dry-run projection.
LAUNCH_SIGNALS_COLLECTION = "launch_signals"
PAYROLL_NAME_FILTER_SIGNAL = "payroll_name_filter_retirement_ready"
ACTOR = "system:launch_migration"

LEGACY_STAFF_STATUS_TO_TASK = {
    "open": "scheduled",
    "in_progress": "scheduled",
    "blocked": "scheduled",
    "complete": "completed",
}
LEGACY_INVENTORY_CATEGORIES = ("feed", "hay", "bedding", "supplement", "medical", "other")
LEGACY_MEDIA_VISIBILITY = {"owner_only": "owner_facing", "staff": "internal", "barn": "internal"}

# RF8's identity fields: (collection, id key, name key)
STAFF_IDENTITY_TARGETS = (
    ("staff_shifts", "staff_user_id", "staff_name"),
    ("staff_task_assignments", "assigned_user_id", "assigned_to"),
    ("shift_handoff_reports", "outgoing_staff_user_id", "outgoing_staff"),
    ("shift_handoff_reports", "incoming_staff_user_id", "incoming_staff"),
    ("time_clock_entries", "staff_user_id", "staff_name"),
)

CATEGORIES = ("staff_tasks", "supply_inventory", "owner_media_updates", "staff_identity", "leasee_access",
              "limited_trial")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


def _report(category: str) -> Dict[str, Any]:
    return {"category": category, "scanned": 0, "migrated": 0, "skipped_already": 0, "unresolved": []}


def _pending_query(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    q: Dict[str, Any] = {"migrated_to": {"$exists": False}, "archived_at": {"$exists": False}}
    q.update(extra or {})
    return q


async def _archive_legacy(db, collection: str, row: Dict[str, Any], target: str, target_id: str, now: datetime) -> None:
    await db[collection].update_one(
        {"id": row["id"]},
        {"$set": {"migrated_to": {"collection": target, "id": target_id, "at": iso(now)},
                  "archived_at": iso(now), "archived_by": ACTOR, "archived_reason": "migrated_to_canonical"}},
    )


async def _audit(category: str, report: Dict[str, Any], barn_id: Optional[str] = None) -> None:
    await audit.record(
        action=f"launch_migration.{category}", actor_role="system", barn_id=barn_id,
        resource_type="migration", resource_id=category,
        metadata={k: v for k, v in report.items() if k != "unresolved"} | {"unresolved": len(report["unresolved"])},
    )


# --- 1. staff task assignments -> Task Engine --------------------------------------

def task_from_legacy_assignment(row: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    data = row.get("data") or {}
    status = LEGACY_STAFF_STATUS_TO_TASK.get((data.get("status") or "open").lower(), "scheduled")
    scheduled = parse_iso(data.get("due_at")) or parse_iso(row.get("created_at")) or now
    ts = iso(now)
    doc = {
        "id": new_id(),
        "tenant_id": TENANT_ID,
        "barn_id": row.get("barn_id") or PRIMARY_BARN_ID,
        "template_id": None,
        "category": "custom",
        "title": (data.get("title") or "Task").strip(),
        "linked_horse_ids": [],
        "linked_location_id": None,
        "assignee_user_id": data.get("assigned_user_id") or None,
        "assignee_role": None,
        "scheduled_at": iso(scheduled),
        "window_start": iso(scheduled),
        "window_end": iso(scheduled),
        "window_minutes_before": 0,
        "window_minutes_after": 0,
        "priority": "standard",
        "status": status,
        "payload": {
            "legacy_source": "staff_task_assignments",
            "legacy_record_id": row.get("id"),
            "legacy_status": data.get("status"),
            "assigned_to_name": data.get("assigned_to"),
            "handoff_notes": data.get("handoff_notes"),
        },
        "notes": data.get("handoff_notes") or None,
        "client_completion_id": None,
        "created_at": row.get("created_at") or ts,
        "updated_at": ts,
    }
    if status == "completed":
        doc["completed_at"] = data.get("completed_at") or row.get("updated_at") or ts
        doc["completed_by_user_id"] = data.get("completed_by_user_id")
    return doc


async def migrate_staff_tasks(db, *, dry_run: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or now_utc()
    report = _report("staff_tasks")
    rows = await db.staff_task_assignments.find(_pending_query(), {"_id": 0}).to_list(100_000)
    report["scanned"] = len(rows)
    for row in rows:
        if not (row.get("data") or {}).get("title"):
            report["unresolved"].append({"id": row.get("id"), "reason": "no_title"})
            continue
        doc = task_from_legacy_assignment(row, current)
        report["migrated"] += 1
        if dry_run:
            continue
        await db.tasks.insert_one(doc)
        await db.task_events.insert_one({
            "id": new_id(), "tenant_id": TENANT_ID, "barn_id": doc["barn_id"], "event_type": "task.created",
            "task_id": doc["id"], "category": doc["category"], "actor_user_id": ACTOR,
            "subject_horse_ids": [], "location_id": None, "occurred_at": iso(current),
            "payload_snapshot": {"title": doc["title"], "priority": doc["priority"],
                                 "scheduled_at": doc["scheduled_at"], "payload": doc["payload"],
                                 "migration": "staff_task_assignments"},
        })
        await _archive_legacy(db, "staff_task_assignments", row, "tasks", doc["id"], current)
    if not dry_run:
        await _audit("staff_tasks", report)
    return report


# --- 2. supply inventory -> Inventory ------------------------------------------------

def inventory_from_legacy_item(row: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    data = row.get("data") or {}
    category = (data.get("category") or "other").lower()
    if category not in LEGACY_INVENTORY_CATEGORIES:
        category = "other"
    notes = [n for n in ((data.get("notes") or "").strip(), ) if n]
    if data.get("location"):
        notes.append(f"Location: {data['location']}")
    if data.get("status"):
        notes.append(f"Legacy status: {data['status']}")

    def _num(value: Any) -> Optional[float]:
        # FF-24-R001: a missing or unreadable legacy count is unknown, never zero.
        from core.inventory_stock import confirmed_quantity
        return confirmed_quantity(value)

    return {
        "id": new_id(),
        "barn_id": row.get("barn_id") or PRIMARY_BARN_ID,
        "category": category,
        "name": (data.get("name") or "Item").strip(),
        "unit": (data.get("unit") or "each").strip(),
        "quantity": _num(data.get("quantity")),
        "reorder_at": _num(data.get("reorder_at")),
        "vendor": data.get("vendor") or None,
        "cost_per_unit": None,  # the legacy module never recorded a cost
        "notes": "\n".join(notes) or None,
        "legacy_source": "supply_inventory_items",
        "legacy_record_id": row.get("id"),
        "created_at": row.get("created_at") or iso(now),
    }


async def migrate_supply_inventory(db, *, dry_run: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or now_utc()
    report = _report("supply_inventory")
    rows = await db.supply_inventory_items.find(_pending_query(), {"_id": 0}).to_list(100_000)
    report["scanned"] = len(rows)
    for row in rows:
        if not (row.get("data") or {}).get("name"):
            report["unresolved"].append({"id": row.get("id"), "reason": "no_name"})
            continue
        existing = await db.inventory.find_one({"legacy_record_id": row.get("id")}, {"_id": 0, "id": 1})
        if existing:
            report["skipped_already"] += 1
            if not dry_run:
                await _archive_legacy(db, "supply_inventory_items", row, "inventory", existing["id"], current)
            continue
        doc = inventory_from_legacy_item(row, current)
        report["migrated"] += 1
        if dry_run:
            continue
        await db.inventory.insert_one(doc)
        await _archive_legacy(db, "supply_inventory_items", row, "inventory", doc["id"], current)
    if not dry_run:
        await _audit("supply_inventory", report)
    return report


# --- 3. owner media updates -> Owner Updates ---------------------------------------------

def _name_regex(name: str) -> Dict[str, str]:
    return {"$regex": f"^{re.escape(name.strip())}$", "$options": "i"}


async def _resolve_horse(db, barn_id: str, horse_name: str) -> Optional[str]:
    """The one horse in the barn with that name, or None when none or several."""
    rows = await db.horses.find({"barn_id": barn_id, "name": _name_regex(horse_name)}, {"_id": 0, "id": 1}).to_list(5)
    return rows[0]["id"] if len(rows) == 1 else None


def owner_update_from_legacy(row: Dict[str, Any], horse_id: str, now: datetime,
                             audience: Optional[List[str]] = None) -> Dict[str, Any]:
    """The owner update a legacy owner media row becomes. ``audience`` (#1888, the lead's review of 93696836, item 2):
    who reads it, recorded as every publication records its readers: for an owner-facing update the horse's owners
    and lessees at the migration, who read the legacy row before it, and so never a later owner; an internal note,
    no one. Without it (a caller that records none) no audience is recorded, and the update reads by dated evidence
    alone (core/owner_update_publication)."""
    data = row.get("data") or {}
    body = (data.get("caption") or "").strip() or "Photo/video update."
    if data.get("media_url"):
        body = f"{body}\nMedia: {data['media_url']}"
    created = row.get("created_at") or iso(now)
    visibility = LEGACY_MEDIA_VISIBILITY.get((data.get("visibility") or "owner_only").lower(), "internal")
    recorded = {} if audience is None else {
        "audience_user_ids": sorted({uid for uid in audience if isinstance(uid, str) and uid})
        if visibility == "owner_facing" else []}
    return {
        "id": new_id(),
        "barn_id": row.get("barn_id") or PRIMARY_BARN_ID,
        "horse_id": horse_id,
        "body": body,
        "kind": "routine",
        "visibility": visibility,
        "sensitive": False,
        "author_user_id": row.get("created_by") or ACTOR,
        "status": "published",
        "created_at": created,
        "updated_at": iso(now),
        "published_at": created,
        "published_by": row.get("created_by") or ACTOR,
        "reviewed_by": None,
        "review_note": None,
        "archived_at": None,
        "archived_by": None,
        "legacy_source": "owner_media_updates",
        "legacy_record_id": row.get("id"),
        "legacy_media_url": data.get("media_url"),
        # FF-31-R009 (F5a-1): the legacy row's own date, or None when it had none. created_at falls back to the run's
        # time; the ownership fence reads this instead, so an undated pre-sale row migrated after a sale stays undated.
        "legacy_created_at": row.get("created_at"),
        **recorded,
    }


async def migrate_owner_media_updates(db, *, dry_run: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or now_utc()
    report = _report("owner_media_updates")
    rows = await db.owner_media_updates.find(_pending_query(), {"_id": 0}).to_list(100_000)
    report["scanned"] = len(rows)
    for row in rows:
        data = row.get("data") or {}
        horse_name = (data.get("horse_name") or "").strip()
        if not horse_name:
            report["unresolved"].append({"id": row.get("id"), "reason": "no_horse_name"})
            continue
        horse_id = await _resolve_horse(db, row.get("barn_id") or PRIMARY_BARN_ID, horse_name)
        if not horse_id:
            report["unresolved"].append({"id": row.get("id"), "reason": "horse_not_unique", "horse_name": horse_name})
            continue
        existing = await db.owner_updates.find_one({"legacy_record_id": row.get("id")}, {"_id": 0, "id": 1})
        if existing:
            report["skipped_already"] += 1
            if not dry_run:
                await _archive_legacy(db, "owner_media_updates", row, "owner_updates", existing["id"], current)
            continue
        # Item 2: its readers, as any publication records them, at the migration (who read the legacy row then).
        from core import owner_update_publication as publication  # read when used: harnesses stub core modules
        horse = await db.horses.find_one({"id": horse_id, "barn_id": row.get("barn_id") or PRIMARY_BARN_ID}, {"_id": 0}) or {}
        audience = await publication.audience_at_publish(db, horse, iso(current)) if horse else []
        doc = owner_update_from_legacy(row, horse_id, current, audience)
        report["migrated"] += 1
        if dry_run:
            continue
        await db.owner_updates.insert_one(doc)
        await _archive_legacy(db, "owner_media_updates", row, "owner_updates", doc["id"], current)
    if not dry_run:
        await _audit("owner_media_updates", report)
    return report


# --- 4. name-only staff rows -> stable ids ------------------------------------------------

async def _resolve_staff_user(db, barn_id: str, name: str) -> Optional[Dict[str, Any]]:
    """The one same-barn staff user whose full name (or email) matches."""
    query = {"barn_id": barn_id, "role": {"$in": sorted(STAFF_ROLES)},
             "$or": [{"full_name": _name_regex(name)}, {"email": name.strip().lower()}]}
    rows = await db.users.find(query, {"_id": 0, "id": 1, "full_name": 1, "email": 1}).to_list(5)
    return rows[0] if len(rows) == 1 else None


async def backfill_staff_identity(db, *, dry_run: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or now_utc()
    report = _report("staff_identity")
    report["by_collection"] = {}
    for collection, id_key, name_key in STAFF_IDENTITY_TARGETS:
        query = {"archived_at": {"$exists": False},
                 f"data.{name_key}": {"$exists": True, "$nin": ["", None]},
                 "$or": [{f"data.{id_key}": {"$exists": False}}, {f"data.{id_key}": {"$in": ["", None]}}]}
        rows = await db[collection].find(query, {"_id": 0}).to_list(100_000)
        stats = report["by_collection"].setdefault(collection, {"scanned": 0, "backfilled": 0, "unresolved": 0})
        stats["scanned"] += len(rows)
        report["scanned"] += len(rows)
        for row in rows:
            name = (row.get("data") or {}).get(name_key) or ""
            staff = await _resolve_staff_user(db, row.get("barn_id") or PRIMARY_BARN_ID, name)
            if not staff:
                stats["unresolved"] += 1
                report["unresolved"].append({"collection": collection, "id": row.get("id"), "field": name_key,
                                             "name": name, "reason": "staff_not_unique"})
                continue
            stats["backfilled"] += 1
            report["migrated"] += 1
            if dry_run:
                continue
            await db[collection].update_one(
                {"id": row["id"]},
                {"$set": {f"data.{id_key}": staff["id"],
                          f"data.{name_key}": staff.get("full_name") or staff.get("email") or staff["id"],
                          "staff_identity_backfilled_at": iso(current), "updated_at": iso(current)}},
            )
    if not dry_run:
        await _audit("staff_identity", report)
    return report


# --- 5. leasee access (sizing only; FD-08 builds the model) --------------------------------

async def size_leasee_access(db) -> Dict[str, Any]:
    report = _report("leasee_access")
    lessee_signups = await db.users.count_documents({"profile.horse_relationship": "lessee"})
    grants = await db.horse_access_grants.count_documents({"grant_type": "lessee"})
    report.update({"scanned": lessee_signups, "lessee_signups": lessee_signups, "lessee_grants": grants,
                   "note": "No leasee data model exists before FD-08; nothing to migrate. "
                           "Sign-ups declaring a lessee relationship are counted for sizing."})
    return report


# --- 6. limited-trial enforcement -----------------------------------------------------------

async def stamp_limited_trial_expiry(db, *, dry_run: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or now_utc()
    report = _report("limited_trial")
    rows = await db.users.find(
        {"enrollment_path": {"$in": sorted(limited_trial.LIMITED_TRIAL_PATHS)},
         "limited_trial_expires_at": {"$exists": False}},
        {"_id": 0, "id": 1, "created_at": 1, "role": 1, "enrollment_path": 1},
    ).to_list(100_000)
    # FD-30: each limited path serves one role; a row on a path for another
    # role is not a limited-trial account and is left alone.
    rows = [r for r in rows if limited_trial.is_limited_trial_path(r.get("enrollment_path"), r.get("role"))]
    report["scanned"] = len(rows)
    report["already_expired"] = 0
    for row in rows:
        expires = limited_trial.expires_at_for(row.get("created_at"), current)
        if parse_iso(expires) and parse_iso(expires) <= current:
            report["already_expired"] += 1
        report["migrated"] += 1
        if dry_run:
            continue
        await db.users.update_one({"id": row["id"]}, {"$set": {"limited_trial_expires_at": expires}})
    if not dry_run:
        await _audit("limited_trial", report)
    return report


# --- runner ------------------------------------------------------------------------------------

async def run(db, categories: Optional[List[str]] = None, *, dry_run: bool = True,
              now: Optional[datetime] = None) -> Dict[str, Any]:
    wanted = list(categories or CATEGORIES)
    unknown = [c for c in wanted if c not in CATEGORIES]
    if unknown:
        raise ValueError(f"unknown categories: {unknown}")
    current = now or now_utc()
    reports: Dict[str, Any] = {}
    if "staff_identity" in wanted:
        # Identity first, so migrated tasks carry stable assignee ids.
        reports["staff_identity"] = await backfill_staff_identity(db, dry_run=dry_run, now=current)
    if "staff_tasks" in wanted:
        reports["staff_tasks"] = await migrate_staff_tasks(db, dry_run=dry_run, now=current)
    if "supply_inventory" in wanted:
        reports["supply_inventory"] = await migrate_supply_inventory(db, dry_run=dry_run, now=current)
    if "owner_media_updates" in wanted:
        reports["owner_media_updates"] = await migrate_owner_media_updates(db, dry_run=dry_run, now=current)
    if "leasee_access" in wanted:
        reports["leasee_access"] = await size_leasee_access(db)
    if "limited_trial" in wanted:
        reports["limited_trial"] = await stamp_limited_trial_expiry(db, dry_run=dry_run, now=current)
    payroll_name_only = (reports.get("staff_identity", {}).get("by_collection", {})
                         .get("time_clock_entries", {}).get("unresolved"))
    # FD-25: the payroll staff-name filter is retired once no time-clock
    # row is name-only. This is that verification signal.
    payroll_ready = payroll_name_only == 0 if payroll_name_only is not None else None
    if not dry_run and payroll_ready is not None:
        await record_signal(db, PAYROLL_NAME_FILTER_SIGNAL, payroll_ready, now=current,
                            detail={"time_clock_name_only": payroll_name_only})
    return {
        "dry_run": dry_run,
        "generated_at": iso(current),
        "reports": reports,
        "payroll_name_filter_retirement_ready": payroll_ready,
    }


# --- verification signals (FD-25) ------------------------------------------------------------

async def record_signal(db, key: str, value: bool, *, now: Optional[datetime] = None,
                        detail: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Persist one verification signal from an applied run. The latest applied
    run wins, so a later backfill that leaves name-only rows behind reopens
    what an earlier one closed."""
    current = now or now_utc()
    row = {"key": key, "value": bool(value), "verified_at": iso(current), "detail": detail or {}}
    existing = await db[LAUNCH_SIGNALS_COLLECTION].find_one({"key": key}, {"_id": 0})
    if existing:
        await db[LAUNCH_SIGNALS_COLLECTION].update_one({"key": key}, {"$set": row})
    else:
        await db[LAUNCH_SIGNALS_COLLECTION].insert_one(dict(row))
    await audit.record(
        action="launch_migration.signal_recorded", actor_role="system",
        resource_type="launch_signal", resource_id=key,
        metadata={"value": row["value"], "verified_at": row["verified_at"], **(detail or {})},
    )
    return row


async def signal_value(db, key: str) -> Optional[bool]:
    row = await db[LAUNCH_SIGNALS_COLLECTION].find_one({"key": key}, {"_id": 0})
    if not row:
        return None
    return bool(row.get("value"))


async def payroll_name_filter_retired(db) -> bool:
    """FD-25 gate read by the payroll export: True only after an applied
    staff-identity backfill verified that no time-clock row is name-only."""
    return await signal_value(db, PAYROLL_NAME_FILTER_SIGNAL) is True
