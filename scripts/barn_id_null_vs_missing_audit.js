// barn_id_null_vs_missing_audit.js
//
// Paste into `mongosh <connection-string>` against production. Read-only —
// every query is a count_documents equivalent, nothing here writes.
//
// Background: `_backfill_barn_id()` (core/lifespan.py) only catches documents
// where barn_id is entirely ABSENT ({"$exists": false}). A document with an
// EXPLICIT `barn_id: null` is a different, worse case: it is invisible to
// `barn_filter()`'s exact-match query (same as a missing field), but it is
// ALSO invisible to the backfill's own {"$exists": false} filter (the key
// exists, so the backfill skips it) -- so it can never self-correct. This
// script counts both, for every collection worth checking, in three groups.
//
// A nonzero MISSING count means the pre-tenancy legacy backfill has not
// finished (or failed) for that collection -- historical, self-healing on
// next successful boot.
//
// A nonzero NULL count is the one that does not self-heal on its own and is
// worth root-causing before deciding what to do about it.

const results = [];

function audit(collection, note) {
  const coll = db.getCollection(collection);
  const missing = coll.countDocuments({ barn_id: { $exists: false } });
  // Mongo gotcha: {barn_id: null} matches BOTH "field is missing" AND
  // "field is present and explicitly null" -- so this count on its own
  // conflates the two. Subtract `missing` to isolate the explicit-null
  // subset, which is the one _backfill_barn_id can never touch.
  const nullOrMissing = coll.countDocuments({ barn_id: null });
  const explicitNull = nullOrMissing - missing;
  results.push({ collection, missing, explicitNull, note });
}

// ---------------------------------------------------------------------
// GROUP A -- BARN_BACKFILL_COLLECTIONS (core/lifespan.py). Every boot,
// `_backfill_barn_id()` re-runs {"$exists": false} -> set on ALL of these.
// A nonzero `missing` here just means the backfill hasn't caught up yet
// (or is failing silently -- it fail-opens). `explicitNull` here would be
// the more interesting/urgent finding: docs the backfill can never reach.
// ---------------------------------------------------------------------
[
  ["users", "auth/account records"],
  ["horses", "core horse records"],
  ["owners", "owner records"],
  ["riders", "rider records"],
  ["medications", "active medication orders"],
  ["medication_logs", "medication administration history"],
  ["feed_tasks", "feed task instances"],
  ["vet_records", "vet visit records -- ALSO receives task-engine propagated nulls, see Group C"],
  ["farrier_history", "farrier visit records -- ALSO receives task-engine propagated nulls, see Group C"],
  ["injuries", "injury records"],
  ["wellness", "wellness check records"],
  ["lessons", "lesson bookings"],
  ["training", "training session records"],
  ["invoices", "billing invoices -- also see PR B (recurring-invoice dedup)"],
  ["messages", "in-app messages"],
  ["service_requests", "service request tickets"],
  ["incidents", "incident reports"],
  ["locations", "barn locations"],
  ["feed_templates", "feed schedule templates"],
  ["inventory", "inventory items"],
  ["recurring_schedules", "recurring task schedules"],
  ["staff_invites", "staff invitations"],
  ["invites", "generic invitations"],
  ["onboarding_progress", "onboarding progress trackers"],
  ["events", "internal analytics events -- NOT barn_filter-scoped; included only because lifespan.py's list names it, low priority"],
  ["tasks", "task-engine task instances -- ALSO receives task-engine propagated nulls, see Group C"],
  ["task_templates", "task-engine recurrence templates -- SOURCE of the task-engine propagation chain, see Group C"],
  ["task_completions", "task-engine completion records"],
  ["task_events", "task-engine audit trail -- ALSO receives task-engine propagated nulls, see Group C"],
  ["media", "task-engine attached media"],
  // BACKLOG_RESET_COLLECTIONS (routes/backlog.py) -- spread into
  // BARN_BACKFILL_COLLECTIONS via `*BACKLOG_RESET_COLLECTIONS`.
  ["stall_assignments", "backlog: stall map"],
  ["waitlist_entries", "backlog: waitlist"],
  ["pasture_schedules", "backlog: pasture scheduling"],
  ["arena_schedule_blocks", "backlog: arena schedule (also read via barn_filter() directly in routes/operations.py)"],
  ["equipment_items", "backlog: equipment & tack"],
  ["supply_inventory_items", "backlog: supply inventory"],
  ["health_reminders", "backlog: vaccine/coggins reminders"],
  ["health_documents", "backlog: health documents"],
  ["medication_administration_logs", "backlog: medication admin logs"],
  ["injury_lameness_cases", "backlog: injury/lameness tracking"],
  ["weight_condition_entries", "backlog: weight & body condition"],
  ["payment_profiles", "backlog: payments & auto-pay"],
  ["recurring_billing_rules", "backlog: recurring billing rules"],
  ["expenses", "backlog: expenses"],
  ["group_messages", "backlog: group messaging"],
  ["owner_media_updates", "backlog: photo/video owner updates"],
  ["digital_forms", "backlog: forms & signatures"],
  ["emergency_contacts", "backlog: emergency contacts"],
  ["emergency_workflows", "backlog: emergency workflows"],
  ["training_plans", "backlog: training plans & goals"],
  ["show_entries", "backlog: competitions/show entries"],
  ["ride_gps_tracks", "backlog: ride GPS tracks"],
  ["staff_shifts", "backlog: staff scheduling"],
  ["staff_task_assignments", "backlog: staff task assignments"],
  ["shift_handoff_reports", "backlog: shift handoff reports"],
  ["time_clock_entries", "backlog: time clock"],
  ["automation_suggestions", "backlog: AI automation suggestions"],
  ["integration_connections", "backlog: integration readiness"],
  ["offline_sync_queue", "backlog: offline sync queue"],
  ["document_scan_jobs", "backlog: document scanning"],
  ["qr_horse_ids", "backlog: QR horse IDs"],
  ["backlog_audit_events", "backlog: audit trail for the backlog module itself"],
  ["barn_location_share_settings", "backlog: location-share settings"],
  ["arena_schedule_share_settings", "backlog: arena-share settings"],
].forEach(([c, n]) => audit(c, "[Group A: covered by _backfill_barn_id] " + n));

// ---------------------------------------------------------------------
// GROUP B -- read via barn_filter() (exact-match on barn_id) but NOT in
// BARN_BACKFILL_COLLECTIONS. If any of these carry legacy documents that
// predate their route adding barn_filter(), the backfill has never once
// touched them and never will unless BARN_BACKFILL_COLLECTIONS is
// extended. Every current insert path into every one of these was
// verified to stamp barn_id (via stamp_barn() or an inline
// resolve_barn_id(user)), so this is a question about OLD data, not an
// active leak -- see the barn_id report for the reasoning on why these
// are believed (not proven) to postdate the pre-tenancy era.
// ---------------------------------------------------------------------
[
  ["student_profiles", "student/rider guardian profiles"],
  ["horse_transfer_requests", "horse ownership transfer requests"],
  ["audit_log", "compliance/security audit trail -- own docstring claims 'barn-stamped' since inception, worth confirming"],
  ["horse_care_profiles", "HorseOps-1A ledger"],
  ["horse_corrections", "HorseOps-1A ledger"],
  ["horse_daily_check_logs", "HorseOps-1A ledger"],
  ["horse_equipment", "HorseOps-1A ledger"],
  ["horse_ledger_alerts", "HorseOps-1A ledger"],
  ["horse_merges", "HorseOps-1A ledger"],
  ["horse_owner_visibility_policy", "HorseOps-1A ledger"],
  ["horse_passports", "HorseOps-1A ledger"],
  ["horse_provider_assignments", "HorseOps-1A ledger"],
  ["horse_transfers", "horse transfer records (note: distinct from horse_transfer_requests above)"],
  ["owner_updates", "owner update posts"],
  ["provider_invoices", "service-provider invoices"],
  ["trainer_package_purchases", "trainer lesson-package purchases"],
  ["trainer_packages", "trainer lesson-package definitions"],
].forEach(([c, n]) => audit(c, "[Group B: barn_filter-scoped, NOT in _backfill_barn_id's list] " + n));

// ---------------------------------------------------------------------
// GROUP C -- elevated priority. Either explicitly flagged by the user
// (guardian_links -- core/minor_safety.py already defends against a null
// barn_id there with an explicit $or, meaning it has happened at least
// once in this codebase's history) or part of the task_engine.py
// null-propagation chain: six call sites read an UPSTREAM document's
// barn_id with a two-argument `.get("barn_id", PRIMARY_BARN_ID)`, which
// only substitutes the default when the key is ABSENT, not when it is
// explicitly null -- so a null on one task_templates doc propagates
// forward into every tasks/task_events/vet_records/farrier_history
// document generated from it, forever, bypassing stamp_barn() entirely.
// vet_records/farrier_history/tasks/task_templates/task_events are
// already counted in Group A; repeated here because a nonzero
// explicitNull specifically in these means the propagation chain has
// actually fired, which is the thing to root-cause first.
// ---------------------------------------------------------------------
[
  ["guardian_links", "user-flagged: minor_safety.py's own $or already defends against null barn_id here -- proof this has occurred at least once"],
  ["task_templates", "propagation SOURCE: template.get(\"barn_id\", PRIMARY_BARN_ID) at task_engine.py:302"],
  ["tasks", "propagation target of task_templates (line 302->312) and of tasks itself (line 545, auto-scheduled follow-ups)"],
  ["task_events", "propagation target of tasks (line 362, emit_event)"],
  ["vet_records", "propagation target of tasks via _post_complete_hooks (line 583) -- bypasses stamp_barn() entirely"],
  ["farrier_history", "propagation target of tasks via _post_complete_hooks (line 583) -- bypasses stamp_barn() entirely"],
].forEach(([c, n]) => audit(c, "[Group C: elevated priority / null-propagation risk] " + n));

// ---------------------------------------------------------------------
print("collection".padEnd(34), "missing".padEnd(10), "explicit_null".padEnd(14), "note");
results.forEach(r => {
  print(
    r.collection.padEnd(34),
    String(r.missing).padEnd(10),
    String(r.explicitNull).padEnd(14),
    r.note,
  );
});

const flagged = results.filter(r => r.missing > 0 || r.explicitNull > 0);
print("\n--- " + flagged.length + " of " + results.length + " collections have a nonzero count ---");
flagged.forEach(r => {
  print(r.collection + ": missing=" + r.missing + " explicit_null=" + r.explicitNull);
});
