"""core/ai_minor_names.barn_minor_names: a young rider's name is withheld under every name their records carry,
not only the rider record's own (lead, 3 Nov 2026, after the AI provider comparison showed a nickname leaking).
Names typed by riders and guardians add only name-shaped words, never a barn's horse name."""
import asyncio

import pytest

import core.tenancy as tenancy
import core.training_event_guardians as guardians_module
from core.ai_minor_names import THE_RIDER, barn_minor_names, redactor
from services.ai_draft_extractor import draft_system_instruction

COLLECTIONS = ("riders", "student_profiles", "users", "rider_profiles", "guardian_links",
               "guardian_minor_rider_profiles", "horses")


def _match(row, query):
    for key, want in query.items():
        if isinstance(want, dict) and "$in" in want:
            if row.get(key) not in want["$in"]:
                return False
        elif isinstance(want, dict) and "$ne" in want:
            if row.get(key) == want["$ne"]:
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
    def __init__(self, rows):
        self.rows, self.reads = list(rows), []

    def find(self, query, projection=None):
        self.reads.append(query)
        keep = [k for k, v in (projection or {}).items() if v and k != "_id"]
        rows = [r for r in self.rows if _match(r, query)]
        return _Cursor([{k: r[k] for k in keep if k in r} if keep else dict(r) for r in rows])

    async def count_documents(self, query):
        return len([r for r in self.rows if _match(r, query)])


class _DB:
    def __init__(self, **collections):
        for name in COLLECTIONS:
            setattr(self, name, _Coll(collections.get(name, [])))

    def __getitem__(self, name):
        return getattr(self, name)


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
                {"id": "r-adult", "barn_id": "b1", "full_name": "Dana Adult", "student_profile_id": "s2", "minor_status": "adult"}],
        student_profiles=[{"id": "s1", "barn_id": "b1", "display_name": "Philippa G.", "linked_user_id": "u-young"},
                          {"id": "s2", "barn_id": "b1", "minor_status": "adult", "display_name": "Dee", "linked_user_id": "u-adult"}],
        users=[{"id": "u-young", "full_name": "Pippa Grant"}, {"id": "u-adult", "full_name": "Dana Adult"}],
        rider_profiles=[{"user_id": "u-young", "preferred_name": "Pip"}, {"user_id": "u-adult", "preferred_name": "Dee Dee"}],
        guardian_links=[{"guardian_user_id": "g1", "student_profile_id": "s1", "barn_id": "b1", "status": "active"}],
        guardian_minor_rider_profiles=[{"guardian_user_id": "g1", "minor_display_name": "Flip"}],
        horses=[{"id": "h1", "barn_id": "b1", "name": "Sundance"}],
    )


def other_names(db):
    return {m["id"]: m["other_names"] for m in asyncio.run(barn_minor_names(db, READER))}


def test_every_name_on_a_young_riders_linked_records_is_withheld():
    db = linked_barn()
    minors = asyncio.run(barn_minor_names(db, READER))
    assert [m["id"] for m in minors] == ["r-young"]
    # A lone initial ("G.") is not taken as a name: it would withhold the letter everywhere.
    assert minors[0]["other_names"] == ["Flip", "Philippa", "Pip", "Pippa Grant"]
    clean = redactor(minors)
    said = "Pip rode; Pippa Grant and Flip watched; Philippa G. signed; Dee and Dana Adult stayed."
    assert clean(said) == (f"{THE_RIDER} rode; {THE_RIDER} and {THE_RIDER} watched; "
                           f"{THE_RIDER} G. signed; Dee and Dana Adult stayed.")


def test_an_adult_riders_linked_names_are_not_withheld():
    names = " ".join(n for ns in other_names(linked_barn()).values() for n in ns)
    assert not {"Dana", "Adult", "Dee"} & set(names.split())


@pytest.mark.parametrize("typed,kept", [
    ("Emma (age 13)", ["Emma"]),
    ("Emma - beginner", ["Emma"]),
    ("the kid", []),
    ("our daughter Ava", ["Ava"]),
    ("O'Brien-Smith Jr", ["Brien Smith"]),  # split as the redactor splits; the lone "O" and the suffix are not names
    ("pip", ["pip"]),  # case is not a test: a name typed in lower case is still withheld
    ("花子", ["花子"]),
])
def test_a_typed_name_adds_only_name_shaped_words(typed, kept):
    db = linked_barn()
    db.guardian_minor_rider_profiles.rows[0]["minor_display_name"] = typed
    db.rider_profiles.rows[0]["preferred_name"] = ""
    names = other_names(db)["r-young"]
    assert sorted(set(names) - {"Philippa", "Pippa Grant"}) == kept


@pytest.mark.parametrize("typed,said", [
    ("Pip!", "Pip rode"), ("Pip/Pippa", "Pippa rode"), ("Emma_R", "Emma rode"), ("Ava13", "Ava rode"),
    ("Ava2015", "Ava rode"), ("Pip\U0001F434", "Pip rode"), ("Pip;Pippa", "Pippa rode"), ("Ava&Mia", "Mia rode"),
    ("Ava\uff0813\uff09", "Ava rode"),
    ("pip", "Pip rode"),                                  # case is not a test
    ("\u0928\u093f\u0926", "\u0928\u093f\u0926 rode"),                # Devanagari: the vowel sign stays with its letter
    ("\u0e2a\u0e21\u0e0a\u0e32\u0e22", "\u0e2a\u0e21\u0e0a\u0e32\u0e22 rode"),  # Thai
    ("\u0645\u062d\u0645\u062f", "\u0645\u062d\u0645\u062f rode"),           # Arabic
    ("Nguye\u0302\u0303n", "Nguy\u1ec5n rode"),             # typed decomposed, written composed
    ("\u82b1\u5b505\u6b73", "\u82b1\u5b50 rode"),                    # a name joined to a digit
])
def test_a_name_joined_to_digits_punctuation_or_written_in_any_script_is_withheld(typed, said):
    db = linked_barn()
    db.rider_profiles.rows[0]["preferred_name"] = ""   # only the guardian's typed value may supply the name
    db.users.rows[0]["full_name"] = "Kit Moss"
    db.guardian_minor_rider_profiles.rows[0]["minor_display_name"] = typed
    minors = asyncio.run(barn_minor_names(db, READER))
    assert redactor(minors)(said) == f"{THE_RIDER} rode"


def test_ordinary_words_numbers_and_a_horse_named_like_the_nickname_are_left_alone():
    db = linked_barn()
    db.guardian_minor_rider_profiles.rows[0]["minor_display_name"] = "the kid (age 13), beginner"
    db.rider_profiles.rows[0]["preferred_name"] = "Sundance"
    minors = asyncio.run(barn_minor_names(db, READER))
    said = "The farrier may come 13 Nov; the beginner horse Sundance was lame, said the kid."
    assert redactor(minors)(said) == said


def test_a_guardian_name_is_withheld_for_each_of_that_guardians_riders():
    db = linked_barn()
    db.riders.rows.append({"id": "r-sib", "barn_id": "b1", "full_name": "Sam Grant", "student_profile_id": "s3"})
    db.student_profiles.rows.append({"id": "s3", "barn_id": "b1", "display_name": "Sammy"})
    db.guardian_links.rows.append({"guardian_user_id": "g1", "student_profile_id": "s3", "barn_id": "b1", "status": "active"})
    names = other_names(db)
    assert "Flip" in names["r-young"] and names["r-sib"] == ["Flip", "Sammy"]


def test_another_barns_profile_and_another_barns_link_add_nothing():
    db = linked_barn()
    db.riders.rows.append({"id": "r-stray", "barn_id": "b1", "full_name": "Kit Lane", "student_profile_id": "s-other"})
    db.student_profiles.rows.append({"id": "s-other", "barn_id": "b2", "display_name": "Foreign Name"})
    db.guardian_links.rows.append({"guardian_user_id": "g2", "student_profile_id": "s-other", "barn_id": "b2", "status": "active"})
    db.guardian_links.rows.append({"guardian_user_id": "g3", "student_profile_id": "s1", "barn_id": "b2", "status": "active"})
    db.guardian_minor_rider_profiles.rows.append({"guardian_user_id": "g3", "minor_display_name": "Elsewhere"})
    names = other_names(db)
    assert names["r-stray"] == []
    assert "Flip" in names["r-young"] and "Elsewhere" not in names["r-young"]  # this barn's link; another barn's


def test_a_link_that_has_ended_still_counts():
    """A guardian who deletes their account, or whose link a manager ends, typed the name of the same child."""
    db = linked_barn()
    db.guardian_links.rows[0]["status"] = "revoked"
    names = other_names(db)["r-young"]
    assert names == ["Flip", "Philippa", "Pip", "Pippa Grant"]
    assert redactor([{"other_names": names}])("Flip rode") == f"{THE_RIDER} rode"


def test_the_name_a_deletion_leaves_on_an_account_is_not_taken_as_the_riders():
    db = linked_barn()
    db.users.rows[0].update(full_name="Deleted User", nickname="Pepper", account_status="deleted")
    assert other_names(db)["r-young"] == ["Flip", "Pepper", "Philippa", "Pip"]
    db.users.rows[0]["full_name"] = "Pippa Grant"           # marked deleted, with the name still on it
    assert "Pippa Grant" in other_names(db)["r-young"]
    db.users.rows[0].update(full_name="Deleted User", account_status="active")
    assert "Deleted User" in other_names(db)["r-young"]     # what a person typed is taken as a name


def test_an_account_linked_from_its_own_side_or_an_older_field_is_read_too():
    db = linked_barn()
    db.student_profiles.rows[0].pop("linked_user_id")
    db.users.rows[0]["student_profile_id"] = "s1"          # the account's own link back
    db.student_profiles.rows[1]["minor_user_id"] = "u-old"  # an older link field (adult, so unused)
    db.riders.rows.append({"id": "r-legacy", "barn_id": "b1", "full_name": "Lee Park", "student_profile_id": "s4"})
    db.student_profiles.rows.append({"id": "s4", "barn_id": "b1", "display_name": "Lee", "student_user_id": "u-legacy"})
    db.users.rows.append({"id": "u-legacy", "full_name": "Leeann Park"})
    names = other_names(db)
    assert {"Pippa Grant", "Pip"} <= set(names["r-young"])
    assert "Leeann Park" in names["r-legacy"]


def test_no_linked_record_means_nothing_else_is_read():
    db = _DB(riders=[{"id": "r-young", "barn_id": "b1", "full_name": "Mia Lowe"}])
    assert other_names(db) == {"r-young": []}
    assert [name for name in COLLECTIONS if getattr(db, name).reads] == ["riders"]


def test_the_draft_instruction_tells_the_model_never_to_fill_in_or_repeat_a_withheld_riders_name():
    instruction = draft_system_instruction()
    assert 'Where the source says "the rider", a young rider\'s name was withheld' in instruction
    assert "never repeat a name, nickname or initials" in instruction
    assert 'write "the rider" instead' in instruction
