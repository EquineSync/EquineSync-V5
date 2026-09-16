// launch_migration_sizing_audit.js
//
// Paste into `mongosh <connection-string>` against production. Read-only —
// every query is a countDocuments; nothing here writes.
//
// Founder decision FD-2026-09-09-02: every migration and backfill category
// RF18 listed is launch scope, and production row counts size and sequence
// the work. This script produces those counts for the six categories that
// backend/core/launch_migrations.py migrates (run there with --apply only
// after these numbers have been reviewed).

const results = [];

function count(collection, query) {
  return db.getCollection(collection).countDocuments(query);
}

const pending = { migrated_to: { $exists: false }, archived_at: { $exists: false } };

// 1. Staff task assignments -> Task Engine
results.push({
  category: "staff_tasks",
  pending: count("staff_task_assignments", pending),
  already_migrated: count("staff_task_assignments", { migrated_to: { $exists: true } }),
  note: "legacy feature-module tasks that become Task Engine tasks (category custom)",
});

// 2. Supply inventory -> Inventory
results.push({
  category: "supply_inventory",
  pending: count("supply_inventory_items", pending),
  already_migrated: count("supply_inventory_items", { migrated_to: { $exists: true } }),
  canonical_rows: count("inventory", {}),
  note: "legacy supply items that become inventory rows",
});

// 3. Owner media updates -> Owner Updates
results.push({
  category: "owner_media_updates",
  pending: count("owner_media_updates", pending),
  pending_without_horse_name: count("owner_media_updates", {
    ...pending,
    $or: [{ "data.horse_name": { $exists: false } }, { "data.horse_name": "" }, { "data.horse_name": null }],
  }),
  already_migrated: count("owner_media_updates", { migrated_to: { $exists: true } }),
  note: "rows resolve to a horse by exact name within the barn; unresolved rows stay put and are listed by the runner",
});

// 4. Name-only staff rows (RF8 identity fields)
function nameOnly(collection, idKey, nameKey) {
  return count(collection, {
    archived_at: { $exists: false },
    ["data." + nameKey]: { $exists: true, $nin: ["", null] },
    $or: [{ ["data." + idKey]: { $exists: false } }, { ["data." + idKey]: { $in: ["", null] } }],
  });
}
results.push({
  category: "staff_identity",
  staff_shifts: nameOnly("staff_shifts", "staff_user_id", "staff_name"),
  staff_task_assignments: nameOnly("staff_task_assignments", "assigned_user_id", "assigned_to"),
  shift_handoff_reports_outgoing: nameOnly("shift_handoff_reports", "outgoing_staff_user_id", "outgoing_staff"),
  shift_handoff_reports_incoming: nameOnly("shift_handoff_reports", "incoming_staff_user_id", "incoming_staff"),
  time_clock_entries: nameOnly("time_clock_entries", "staff_user_id", "staff_name"),
  note: "rows carrying a staff name but no stable staff id; time_clock_entries must reach 0 before the payroll name filter is retired (FD-25)",
});

// 5. Leasee access (sizing only; FD-08 builds the grant model)
results.push({
  category: "leasee_access",
  lessee_signups: count("users", { "profile.horse_relationship": "lessee" }),
  note: "no leasee data model exists before FD-08; nothing to migrate",
});

// 6. Limited-trial enforcement
results.push({
  category: "limited_trial",
  limited_trial_accounts: count("users", { enrollment_path: "limited_individual_owner_trial", role: "horse_owner" }),
  without_expiry_stamp: count("users", {
    enrollment_path: "limited_individual_owner_trial",
    role: "horse_owner",
    limited_trial_expires_at: { $exists: false },
  }),
  note: "accounts the seven-day rule covers; the runner stamps limited_trial_expires_at from created_at",
});

printjson(results);
