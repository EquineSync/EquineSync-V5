"""core/ai_minor_names.barn_minor_names: a young rider's name is withheld under every name their records carry,
not only the rider record's own (lead, 3 Nov 2026, after the AI provider comparison showed a nickname leaking)."""
import asyncio

import pytest

import core.tenancy as tenancy
import core.training_event_guardians as guardians_module
from core.ai_minor_names import THE_RIDER, barn_minor_names, redactor
from services.ai_draft_extractor import draft_system_instruction


def _match(row, query):
    for key, want in query.items():
        if isinstance(want, dict) and "$in" in want:
            if row.get(key) not in want["$in"]:
                return False
        elif row.get(key) != want:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length):
        return self.rows if length is None else self.rows[:length]


class _Coll:
    def __init__(self, rows, reads):
        self.rows, self.reads = rows, reads

    def find(self, query, projection=None):
        self.reads.append(query)
        keep = [k for k, v in (projection or {}).items() if v and k != "_id"]
        rows = [r for r in self.rows if _match(r, query)]
        return _Cursor([{k: r[k] for k in keep if k in r} if keep else dict(r) for r in rows])

    async def count_documents(self, query):
        return len([r for r in self.rows if _match(r, query)])


class _DB:
    def __init__(self, **collections):
        self.reads = {}
        for name, rows in collections.items():
            self.reads[name] = []
            setattr(self, name, _Coll(rows, self.reads[name]))


@pytest.fixture(autouse=True)
def one_barn(monkeypatch):
    monkeypatch.setattr(tenancy, "barn_filter", lambda reader, query: {**query, "barn_id": "b1"})

    async def adults(db, reader, ids):
        return {"r-adult"}
    monkeypatch.setattr(guardians_module, "adult_rider_ids", adults)


READER = {"id": "u-manager", "barn_id": "b1"}


def linked_barn():
    return _DB(
        riders=[{"id": "r-young", "barn_id": "b1", "full_name": "Philippa Grant", "student_profile_id": "s1"},
                {"id": "r-adult", "barn_id": "b1", "full_name": "Dana Adult", "student_profile_id": "s2"}],
        student_profiles=[{"id": "s1", "barn_id": "b1", "display_name": "Philippa G.", "linked_user_id": "u-young"},
                          {"id": "s2", "barn_id": "b1", "display_name": "Dee", "linked_user_id": "u-adult"}],
        users=[{"id": "u-young", "full_name": "Pippa Grant"}, {"id": "u-adult", "full_name": "Dana Adult"}],
        rider_profiles=[{"user_id": "u-young", "preferred_name": "Pip"}, {"user_id": "u-adult", "preferred_name": "Dee Dee"}],
        guardian_links=[{"guardian_user_id": "g1", "student_profile_id": "s1"}],
        guardian_minor_rider_profiles=[{"guardian_user_id": "g1", "minor_display_name": "Flip"}],
    )


def test_every_name_on_a_young_riders_linked_records_is_withheld():
    db = linked_barn()
    minors = asyncio.run(barn_minor_names(db, READER))
    assert [m["id"] for m in minors] == ["r-young"]
    assert minors[0]["other_names"] == ["Flip", "Philippa G.", "Pip", "Pippa Grant"]
    clean = redactor(minors)
    said = "Pip rode; Pippa Grant and Flip watched; Philippa G. signed; Dee and Dana Adult stayed."
    assert clean(said) == (f"{THE_RIDER} rode; {THE_RIDER} and {THE_RIDER} watched; {THE_RIDER} signed; "
                           "Dee and Dana Adult stayed.")


def test_an_adult_riders_linked_names_are_not_withheld():
    minors = asyncio.run(barn_minor_names(linked_barn(), READER))
    names = {n for m in minors for n in [m.get("full_name"), *m["other_names"]]}
    assert not names & {"Dana Adult", "Dee", "Dee Dee"}


def test_a_guardian_name_is_withheld_for_each_of_that_guardians_riders():
    db = linked_barn()
    db.riders.rows.append({"id": "r-sib", "barn_id": "b1", "full_name": "Sam Grant", "student_profile_id": "s3"})
    db.student_profiles.rows.append({"id": "s3", "barn_id": "b1", "display_name": "Sammy"})
    db.guardian_links.rows.append({"guardian_user_id": "g1", "student_profile_id": "s3"})
    by_id = {m["id"]: m["other_names"] for m in asyncio.run(barn_minor_names(db, READER))}
    assert "Flip" in by_id["r-young"] and "Flip" in by_id["r-sib"]
    assert by_id["r-sib"] == ["Flip", "Sammy"]


def test_no_linked_record_means_nothing_else_is_read():
    db = _DB(riders=[{"id": "r-young", "barn_id": "b1", "full_name": "Mia Lowe"}])
    minors = asyncio.run(barn_minor_names(db, READER))
    assert minors[0]["other_names"] == []
    assert set(db.reads) == {"riders"}  # student profiles, accounts and guardian intakes are never touched


def test_the_draft_instruction_tells_the_model_never_to_fill_in_or_repeat_a_withheld_riders_name():
    instruction = draft_system_instruction()
    assert 'Where the source says "the rider", a young rider\'s name was withheld' in instruction
    assert "never repeat a name, nickname or initials" in instruction
    assert 'write "the rider" instead' in instruction
