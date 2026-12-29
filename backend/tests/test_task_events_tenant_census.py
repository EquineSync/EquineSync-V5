"""Which tenant each task_events writer stores its rows under, read from the backend's source (no database).

The staff horse timeline and staff activity list the task engine's tenant, "default" (task_engine.py,
``horse_timeline`` and ``staff_activity``). The task engine's events are stored there. A notice the collection queues
for its own readers is stored under its writer's tenant (core/message_notices.TENANT, core/owner_update_email.TENANT,
core/restock_notices.TENANT), so message, owner-update and restock notices stay out of the staff timeline read.

Every backend file (tests aside) that writes to task_events or names it is listed below with what it does. A new file,
a new write in a listed file, or a change to the line that sets a writer's tenant fails here until someone decides
which tenant its rows belong under, and so whether the staff reads list them."""
from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
WRITE = re.compile(r"task_events\s*\.\s*(insert_one|insert_many|update_one|update_many|replace_one|find_one_and_update"
                   r"|bulk_write|delete_one|delete_many)\s*\(")
NAMED = re.compile(r"""["']task_events["']""")

# path: (direct writes to task_events in the file, what the file does with the collection)
CENSUS = {
    "task_engine.py": (2, "creates every task event (emit_event) under its caller's tenant: \"default\" or the "
                          "task's own, and adds a resent completion's side effects to the event its first attempt "
                          "wrote; listed by the staff reads"),
    "core/care_hay_fed.py": (2, 'creates hay feeding events under w1.TENANT, "default" (one built by '
                                "TaskEngine.build_w1_hay_occurrences from the plan), and voids one through "
                                "emit_event; listed by the staff reads"),
    "core/care_hay_change.py": (0, "returns hay-change events under the plan's tenant, w1.TENANT, for "
                                   "core/care_instruction_versions to store; listed by the staff reads"),
    "core/restock_notices.py": (1, 'creates a restock notice per recipient under TENANT "restock_notices"; kept out '
                                   "of the staff reads"),
    "core/launch_migrations.py": (1, 'creates a task.created event per migrated staff task under TENANT_ID "default"'
                                     "; listed by the staff reads"),
    "core/turnout_recording.py": (3, "creates turnout completion, duplicate and void events under 'default'"
                                     "; listed by the staff reads"),
    "core/feed_schedule.py": (0, "returns hay-care events (TaskEngine.build_w1_hay_occurrences, the plan's tenant) for "
                                 "core/care_instruction_versions to store; listed by the staff reads"),
    "core/message_notices.py": (1, 'creates a message notice under TENANT "message_notices"; kept out of the '
                                   "staff reads"),
    "core/owner_update_email.py": (3, "creates care and training owner-update notices under TENANT "
                                      '"owner_update_email", and claims one for its digest; kept out of the '
                                      "staff reads"),
    "notifications.py": (8, "updates the delivery state of the notices it sends; creates none"),
    "core/care_note_review.py": (0, "updates an event's notes review; creates none"),
    "core/horse_merge_registry.py": (0, "moves a merged horse's rows to the horse kept; creates none"),
    "core/community_help.py": (0, "names it among a transaction's collections; writes through the task engine"),
    "scripts/sample_barn/sends.py": (0, "claims the notices the app queues while the sample barn is seeded; "
                                        "creates none"),
    "scripts/sample_barn/teardown.py": (0, "deletes the sample barn's rows"),
    "seed_data.py": (0, "names it among the collections a reseed clears"),
    "core/lifespan.py": (0, "names it among the collections whose indexes start-up builds"),
    "core/care_authority_policies.py": (0, "maps it to a policy resource name"),
    "core/care_capability_matrix.py": (0, "names it in capability rows"),
    "core/rf6_canonical_systems_consolidation.py": (0, "names it in a status check's text"),
}

# A writer the scan above can't see: it stores whatever rows core/feed_schedule and core/care_hay_change return,
# task_events among them.
INDIRECT = {"core/care_instruction_versions.py": "stores core/feed_schedule's hay-care rows and core/care_hay_change's "
                                                  'hay-change rows, its plan under TENANT "default"; listed by the '
                                                  "staff reads"}

# path: [(source that sets the tenant of the rows the file creates, how many times it appears)]
TENANT_SOURCES = {
    "task_engine.py": [('DEFAULT_TENANT_ID = "default"', 1),
                       ('event = {"_id": event_id, "id": event_id, "tenant_id": plan["tenant_id"],', 1)],
    "core/care_instruction_versions.py": [('TENANT = "default"', 1), ('"tenant_id": TENANT,', 1)],
    "core/launch_migrations.py": [('TENANT_ID = "default"', 1), ('"id": new_id(), "tenant_id": TENANT_ID,', 1)],
    "core/turnout_recording.py": [("return {'id': event_id, 'tenant_id': 'default',", 1)],
    "core/message_notices.py": [('TENANT = "message_notices"', 1), ('"id": eid, "tenant_id": TENANT,', 1)],
    "core/owner_update_email.py": [('TENANT = "owner_update_email"', 1), ('"id": eid, "tenant_id": TENANT,', 2)],
    "core/care_hay_fed.py": [('"_id": event_id, "id": event_id, "tenant_id": w1.TENANT, "barn_id": '
                              'scope["barn_id"],', 1)],
    "core/care_hay_change.py": [('"meal_id": data.meal_id, "barn_id": barn_id, "tenant_id": w1.TENANT,', 1),
                                ('"_id": event_id, "id": event_id, "tenant_id": plan["tenant_id"], "barn_id": '
                                 'plan["barn_id"],', 1)],
    "core/restock_notices.py": [('TENANT = "restock_notices"', 1), ('"_id": eid, "id": eid, "tenant_id": TENANT,', 1)],
}

# emit_event stores the tenant its caller passes: the task engine's, or the task's own (stored under the engine's).
# w1.TENANT is core/care_instruction_versions.TENANT, "default" (TENANT_SOURCES above).
EMIT_TENANTS = {"tenant_id", "DEFAULT_TENANT_ID", 'task.get("tenant_id") or "default"', 'task_scope.get("tenant_id")',
                'done.get("tenant_id")', "w1.TENANT"}
# TaskEngine._emit_once passes its caller's arguments on to emit_event, so its calls are read in emit_event's place.
FORWARD = "await self.emit_event(**event)"


def _source(path: str) -> str:
    return (BACKEND / path).read_text(encoding="utf-8")


def _backend_files():
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND)
        if rel.parts[0] == "tests" or "__pycache__" in rel.parts:
            continue
        yield rel.as_posix(), path.read_text(encoding="utf-8")


def test_every_file_that_writes_or_names_task_events_is_in_the_census():
    found = {rel: len(WRITE.findall(src)) for rel, src in _backend_files() if WRITE.search(src) or NAMED.search(src)}
    listed = {rel: writes for rel, (writes, _what) in CENSUS.items()}
    assert found == listed, (
        "task_events writers changed. Decide which tenant the new rows are stored under (the staff timeline and staff "
        "activity list \"default\"), then record the file and its write count in CENSUS. "
        f"Not listed or count changed: {sorted(set(found.items()) - set(listed.items()))}; "
        f"listed but not found: {sorted(set(listed.items()) - set(found.items()))}")


def test_each_creating_writer_stores_the_tenant_the_census_says():
    for path, sources in TENANT_SOURCES.items():
        src = _source(path)
        for text, times in sources:
            assert src.count(text) == times, f"{path}: the line that sets its rows' tenant changed: {text!r}"


def test_the_indirect_writer_still_stores_feed_schedules_rows():
    assert "build_w1_hay_records(" in _source("core/care_instruction_versions.py")
    assert '*[("task_events", e) for e in events]' in _source("core/feed_schedule.py")
    assert set(INDIRECT) <= set(TENANT_SOURCES)


def test_emit_event_stores_the_task_engines_tenant_or_the_tasks_own():
    engine = _source("task_engine.py")
    body = engine[engine.index("    async def emit_event("):]
    body = body[:body.index("\n    # --", 1)]
    assert '"tenant_id": tenant_id,' in body
    once = engine[engine.index("    async def _emit_once("):]
    assert engine.count(FORWARD) == 1 and FORWARD in once[:once.index("\n    async def ", 1)]
    calls, forwards = [], 0
    for rel, src in _backend_files():
        for match in re.finditer(r"(?<!def )\b(?:emit_event|_emit_once)\(", src):
            if rel == "task_engine.py" and src.startswith("**event)", match.end()):
                forwards += 1   # _emit_once's own pass-through: its callers are read instead
                continue
            tenant = re.search(r"tenant_id\s*=\s*(.+?)\s*,\s*(?:\w+\s*=|\n)", src[match.end():match.end() + 600])
            calls.append((rel, tenant.group(1).strip() if tenant else None))
    assert calls and forwards == 1, ("no emit_event calls found, or _emit_once no longer passes its caller's "
                                     "arguments on")
    strays = [(rel, tenant) for rel, tenant in calls if tenant not in EMIT_TENANTS]
    assert not strays, f"an emit_event call stores another tenant; decide whether the staff reads list it: {strays}"


def test_the_staff_reads_list_the_task_engines_tenant():
    engine = _source("task_engine.py")
    timeline = engine[engine.index("    async def horse_timeline("):engine.index("    async def staff_activity(")]
    activity = engine[engine.index("    async def staff_activity("):engine.index("    # -- analytics rollup")]
    assert '"tenant_id": DEFAULT_TENANT_ID,' in timeline
    assert '{"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id,' in activity
