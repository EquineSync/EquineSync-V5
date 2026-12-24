"""Every read of the six clinical collections leaves out what the old barn archived when it removed what it kept about a
horse that left (core/retained_archive.NOT_ARCHIVED; the lead on #1672, 8033271976: a missed read would show the old
barn a row it removed). Like the merge registry's guard (test_c81_merge_registry.py): a new read can't skip it.

- A direct read (``db.vet_records.find(...)``) carries the clause in its own call: ``NOT_ARCHIVED`` or
  ``not_archived(...)``.
- A module that names one of the six and reads by ``db[...]`` is reviewed below: it applies the clause itself, or
  says why it reads archived rows.
- The shared list reader (core/helpers.list_collection) applies it for the six."""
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
