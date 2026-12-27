"""Every read of the six clinical collections leaves out what the old barn archived when it removed what it kept about a
horse that left (core/retained_archive.NOT_ARCHIVED; the lead on #1672, 8033271976: a missed read would show the old
barn a row it removed). Like the merge registry's guard (test_c81_merge_registry.py): a new read can't skip it.

- A direct read (``db.vet_records.find(...)``) carries the clause in its own call: ``NOT_ARCHIVED`` or
  ``not_archived(...)``.
- A module that names one of the six and reads by ``db[...]`` is reviewed below: it applies the clause itself, or
  says why it reads archived rows.
- The shared list reader (core/helpers.list_collection) applies it for the six.

Every write is guarded the same way (the lead on #2298, 8115658672): a write by id could change or remove an archived
row without reading it first.

- A direct write (``db.medication_logs.update_one(...)``) carries the clause in its own call, or is listed in
  ``DIRECT_WRITE_REASONS`` with why it can't change an archived row.
- A module that names one of the six and writes by ``db[...]`` is listed in ``GENERIC_WRITERS``. Each of its writes
  carries the clause in its call, or writes a collection the module lists, with why that write leaves an archived row
  alone."""
from __future__ import annotations

import re
from pathlib import Path

from core import retained_archive as ra

BACKEND = Path(__file__).resolve().parents[1]
READ = r"(?:find_one_and_update|find_one|find|count_documents|aggregate|distinct)"
DIRECT = re.compile(rf"\bdb\.({'|'.join(ra.COLLECTIONS)})\.{READ}\(")
GENERIC = re.compile(rf"\bdb\[(?:[^\[\]]|\[[^\]]*\])+\]\.{READ}\(")   # db[name], db[mod["collection"]]
LITERAL = re.compile(r"""["'](""" + "|".join(ra.COLLECTIONS) + r""")["']""")
CLAUSE = ("NOT_ARCHIVED", "not_archived(")
WRITE = (r"(?:update_one|update_many|delete_one|delete_many|replace_one|find_one_and_delete|find_one_and_replace"
         r"|bulk_write)")
DIRECT_WRITE = re.compile(rf"\bdb\.({'|'.join(ra.COLLECTIONS)})\.{WRITE}\(")
GENERIC_WRITE = re.compile(rf"\bdb\[((?:[^\[\]]|\[[^\]]*\])+)\]\.{WRITE}\(")   # group 1: what's between the brackets

# Modules that name one of the six and read with db[...]. "applies" means the module carries the clause on those reads;
# anything else is the reason it reads an archived row, or reads none of the six that way.
GENERIC_READERS = {
    "core/barn_joining.py": ("counts the rows the old shared barn still holds before accounts leave it: a count, "
                             "never a row shown"),
    "core/clinical_correction_requests.py": "applies",
    "core/clinical_corrections.py": "applies",
    "core/corrections.py": "reads correction records, never the rows they correct",
    "core/health_module_fence.py": "applies",
    "core/horse_ledger_grants.py": "applies",
    "core/horse_moves.py": "applies",
    "core/metric_contracts.py": "applies",
    "core/owner_update_email.py": "names wellness only as an update's kind; it reads training updates and its ledger",
    "core/retention.py": "the purge itself: it reads archived rows to remove them seven years after the removal",
    "routes/backlog.py": "applies",
    "routes/care.py": "applies",
}


# A direct write without the clause, found by a piece of its call's text, and why it leaves an archived row alone.
DIRECT_WRITE_REASONS = {
    ("routes/care.py", '{"$setOnInsert": doc}'): (
        "the dose's idempotent upsert sets fields only when it inserts: it never changes a row it finds, archived or "
        "not"),
}

# Modules that name one of the six and write with db[...]: what between the brackets names a collection that write
# leaves an archived row alone in, and why. Any other db[...] write in the module carries the clause in its call.
GENERIC_WRITERS = {
    "core/barn_joining.py": {"COLLECTION": "barn join requests"},
    "core/clinical_correction_requests.py": {"COLLECTION": "correction requests, never the rows they correct"},
    "core/clinical_corrections.py": {},
    "core/corrections.py": {"COLLECTION": "correction records, never the rows they correct"},
    "core/horse_moves.py": {
        "SALE_REQUESTS": "sale requests",
        "name": "the archive stamp itself: each query carries ra.NOT_ARCHIVED where to_archive builds it",
    },
    "core/lifespan.py": {"coll": ("the startup barn_id backfill: it writes only rows with no barn_id, and an archived "
                                  "row keeps the barn_id the removal selected it by")},
    "core/retention.py": {
        "LEGAL_HOLDS_COLLECTION": "legal holds",
        "collection": ("the purge, which removes a row past its retention, an archived one seven years after the "
                       "removal, and the abandoned-upload sweep, over upload collections"),
        "name": "a deleted account's own rows and its rider-health readings, none of the six",
    },
    "routes/backlog.py": {"BACKLOG_LOCATION_SHARE_COLLECTION": "a barn's location sharing",
                          "BACKLOG_ARENA_SHARE_COLLECTION": "a barn's arena sharing"},
    "seed_data.py": {"collection": "the local seed reset, which empties a development database"},
}


def _sources():
    for folder in ("core", "routes", "services"):
        if (BACKEND / folder).is_dir():
            yield from (BACKEND / folder).rglob("*.py")
    yield from BACKEND.glob("*.py")


def _rel(path: Path) -> str:
    return path.relative_to(BACKEND).as_posix()


def _call(text: str, opening: int) -> str:
    """The call's argument text, from its opening parenthesis to the one that closes it."""
    depth = 0
    for i in range(opening, min(len(text), opening + 4000)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[opening:i + 1]
    return text[opening:opening + 4000]


def test_every_direct_read_leaves_out_an_archived_row():
    missing = []
    for path in _sources():
        text = path.read_text(errors="ignore")
        for match in DIRECT.finditer(text):
            if not any(c in _call(text, match.end() - 1) for c in CLAUSE):
                missing.append(f"{_rel(path)}:{text.count(chr(10), 0, match.start()) + 1} db.{match.group(1)}")
    assert not missing, f"Add retained_archive.NOT_ARCHIVED to these reads: {missing}"


def test_every_module_reading_them_by_name_is_reviewed():
    found = {_rel(path) for path in _sources()
             if LITERAL.search(text := path.read_text(errors="ignore")) and GENERIC.search(text)}
    assert sorted(found - set(GENERIC_READERS)) == [], "Review these db[...] readers and list them in GENERIC_READERS"
    assert sorted(set(GENERIC_READERS) - found) == [], "These no longer read the six by name: take them off the list"


def test_a_reviewed_module_that_applies_the_clause_still_does():
    lost = [rel for rel, why in GENERIC_READERS.items()
            if why == "applies" and not any(c in (BACKEND / rel).read_text(errors="ignore") for c in CLAUSE)]
    assert not lost, lost


def test_the_shared_list_reader_leaves_them_out():
    text = (BACKEND / "core" / "helpers.py").read_text(errors="ignore")
    body = text[text.index("async def list_collection"):]
    assert "retained_archive" in body[:1200] and any(c in body[:1200] for c in CLAUSE)


def test_every_direct_write_leaves_an_archived_row_alone():
    missing, used = [], set()
    for path in _sources():
        text = path.read_text(errors="ignore")
        for match in DIRECT_WRITE.finditer(text):
            call = _call(text, match.end() - 1)
            if any(c in call for c in CLAUSE):
                continue
            reason = [key for key in DIRECT_WRITE_REASONS if key[0] == _rel(path) and key[1] in call]
            used.update(reason)
            if not reason:
                missing.append(f"{_rel(path)}:{text.count(chr(10), 0, match.start()) + 1} db.{match.group(1)}")
    assert not missing, f"Add retained_archive.NOT_ARCHIVED to these writes, or list why: {missing}"
    assert sorted(set(DIRECT_WRITE_REASONS) - used) == [], "These listed writes are gone: take them off the list"


def test_every_module_writing_them_by_name_is_reviewed():
    found = {_rel(path) for path in _sources()
             if LITERAL.search(text := path.read_text(errors="ignore")) and GENERIC_WRITE.search(text)}
    assert sorted(found - set(GENERIC_WRITERS)) == [], "Review these db[...] writers and list them in GENERIC_WRITERS"
    assert sorted(set(GENERIC_WRITERS) - found) == [], "These no longer write the six by name: take them off the list"


def test_each_reviewed_write_carries_the_clause_or_names_a_listed_collection():
    missing, used = [], set()
    for rel, listed in GENERIC_WRITERS.items():
        text = (BACKEND / rel).read_text(errors="ignore")
        for match in GENERIC_WRITE.finditer(text):
            target = match.group(1).strip()
            if target in listed:
                used.add((rel, target))
            elif not any(c in _call(text, match.end() - 1) for c in CLAUSE):
                missing.append(f"{rel}:{text.count(chr(10), 0, match.start()) + 1} db[{target}]")
    assert not missing, f"Add retained_archive.NOT_ARCHIVED to these writes, or list the collection and why: {missing}"
    stale = sorted((rel, target) for rel, listed in GENERIC_WRITERS.items() for target in listed)
    assert [key for key in stale if key not in used] == [], "These listed writes are gone: take them off the list"
