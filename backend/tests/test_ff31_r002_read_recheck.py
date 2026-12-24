"""FF-31-R002 PR C: withheld files, and every read rechecking a file's state (``attachment_read_recheck``, dormant).

The lead's start (#1701, 7 Dec 2026) and the founder's CM-19:
- an infected scan result withholds a file automatically;
- the uploader, or barn management, may withhold a sent file ("barn management may withhold any sent attachment in
  their barn"), and who withheld it, and when, is recorded;
- the message stays visible, with a neutral placeholder and no filename (the placeholder's own ``filename`` is the
  fixed words "File withheld", never the file's: the lead, 8021765240);
- new files wait for a clean result, and files already uploaded stay open while they're scanned (founder 3e1-2).
With the switch off nothing changes. Real Mongo, the app's own routes, synthetic people and files; nothing is scanned.
"""
from __future__ import annotations

import asyncio
import os

import motor.motor_asyncio
import pytest

import storage
from core import attachment_scan
from ff31_scan_store import VersionedStore, record_bound_clean
from test_ff31_r002_scan_gate import ADMIN, GROOM, _download, _listed, _record, _set_state, _uploaded
from test_message_attachment_confirm_bind import BARN, _headers, _seed, _send
from test_ff31_r002_withheld_placeholder import PLACEHOLDER

RECHECK = "attachment_read_recheck"


def _switches(monkeypatch, *names):
    if names:
        monkeypatch.setenv("COMMS_FEATURES", ",".join(names))
    else:
        monkeypatch.delenv("COMMS_FEATURES", raising=False)


@pytest.fixture
def recheck_on(monkeypatch):
    _switches(monkeypatch, RECHECK)


@pytest.fixture
def both_on(monkeypatch):
    _switches(monkeypatch, RECHECK, attachment_scan.GATE)


def _sent_file(client, actor=ADMIN):
    """A file sent in a message addressed to the other person (a groom may not post a barn-wide notice)."""
    att = _uploaded(client, actor)
    to = "ma_groom" if actor == ADMIN else "ma_admin"
    sent = client.post("/api/messages", headers=_headers(*actor),
                       json={"to_user_id": to, "subject": "Farrier Friday", "body": "Bring Comet in",
                             "attachment_ids": [att]})
    assert sent.status_code == 200, sent.text
    return att, sent.json()["id"]


def _withhold(client, actor, attachment_id):
    return client.post(f"/api/messages/attachments/{attachment_id}/withhold", headers=_headers(*actor))


def _audits(db):
    return list(db.audit_log.find({"action": "message.attachment.withheld"}, {"_id": 0}))


# ---------------- The switch ----------------

def test_with_the_switch_off_an_infected_state_changes_nothing_and_nothing_can_be_withheld(client,
                                                                                            isolated_app_database,
                                                                                            monkeypatch):
    """With the switch off an infected result is PR B's to judge (with the gate off too: nothing is gated), and the
    withhold route answers 404 and writes nothing. A withheld mark is honoured whatever the switches say (B4, below)."""
    _switches(monkeypatch)
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": "infected"}})
    listed = _listed(client, GROOM, message_id)
    assert [a["id"] for a in listed] == [att] and "filename" in listed[0]
    assert _download(client, GROOM, message_id, att).status_code == 200
    assert _withhold(client, ADMIN, att).status_code == 404
    assert _audits(db) == []
    assert "withheld" not in db.message_attachments.find_one({"id": att})


# ---------------- B4: a withheld file stays withheld whatever the switches say ----------------

# What core/attachment_withholding.py writes on every sent row of the file it withholds.
WITHHELD = {"at": "2026-12-18T00:00:00+00:00", "by": "management", "by_user_id": "ma_admin"}


@pytest.mark.parametrize("switches", [(), (attachment_scan.GATE,)], ids=["both-off", "gate-only"])
def test_a_withheld_file_stays_withheld_when_the_recheck_is_switched_off(client, isolated_app_database, monkeypatch,
                                                                         switches):
    """B4 (lead, #2110): a withhold is a person's decision about their file, and switching the recheck off again must
    not reopen it. Its download is refused, and a list that reads the files leaves it out. A file that isn't withheld
    answers exactly as before. With both switches off the message list reads no file rows, so it can't tell (one
    extra read a page would); the file still doesn't open."""
    db = isolated_app_database
    _seed(db)
    _switches(monkeypatch, RECHECK)
    held, held_message = _sent_file(client)
    kept, kept_message = _sent_file(client)
    assert _withhold(client, ADMIN, held).status_code == 200
    _switches(monkeypatch, *switches)                                        # the recheck switched off again
    if switches:   # found clean under the gate alone, so the gate would open both
        for att in (held, kept):
            _set_state(db, att, "clean")
    assert _download(client, GROOM, held_message, held).status_code == 404
    assert _download(client, GROOM, kept_message, kept).status_code == 200    # not withheld: as before
    assert [a["id"] for a in _listed(client, GROOM, kept_message)] == [kept]
    if switches:
        assert _listed(client, GROOM, held_message) == []


def test_the_participant_conversation_leaves_out_a_withheld_file_with_the_switches_off(client, isolated_app_database,
                                                                                       monkeypatch):
    """B4: the conversation reads its files, so a withheld one is left out (no placeholder: that is the recheck's,
    and needs its read by id). A file that isn't withheld is listed as before."""
    from test_participant_inbox_reads import BARN as INBOX_BARN, headers, seed
    _switches(monkeypatch)
    db = seed(isolated_app_database)
    files = [{"id": i, "filename": f"{i}.pdf", "mime_type": "application/pdf", "byte_size": 10}
             for i in ("held", "kept")]
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": files}})
    base = {"message_id": "incoming-owner", "barn_id": INBOX_BARN, "status": "uploaded"}
    db.message_attachments.insert_many([{**base, **files[0], "withheld": dict(WITHHELD)}, {**base, **files[1]}])
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    assert view.json()["messages"][0]["attachments"] == [files[1]]


def test_the_owner_message_staff_read_leaves_out_a_withheld_file_with_the_switches_off(client, isolated_app_database,
                                                                                       monkeypatch):
    from test_ordinary_owner_messages import canonical_root, setup, staff_read
    from test_participant_inbox_reads import BARN as INBOX_BARN
    _switches(monkeypatch)
    db = setup(isolated_app_database)
    root = canonical_root(client)
    db.messages.update_one({"id": root}, {"$set": {"attachments": [{"id": "held-file"}, {"id": "kept-file"}]}})
    base = {"message_id": root, "barn_id": INBOX_BARN, "status": "uploaded", "mime_type": "text/plain", "byte_size": 9}
    db.message_attachments.insert_many([
        {**base, "id": "held-file", "filename": "PRIVATE NAME.txt", "withheld": dict(WITHHELD)},
        {**base, "id": "kept-file", "filename": "Kept.txt"}])
    result = staff_read(client, root)
    assert result.status_code == 200, result.text
    assert result.json()["messages"][0]["attachments"] == [
        {"id": "kept-file", "filename": "Kept.txt", "mime_type": "text/plain", "byte_size": 9}]
    assert "PRIVATE NAME" not in result.text


def test_correction_evidence_that_is_withheld_is_refused_with_the_switches_off(client, isolated_app_database,
                                                                               monkeypatch):
    from core import hlc_features
    from test_clinical_correction_requests import _Holding, _asked, _injury, _upload
    from test_clinical_corrections import _as, _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    _switches(monkeypatch)
    db = isolated_app_database
    hlc_seed(db)
    rid = _injury(client)
    att = _upload(client)
    request_id = _asked(client, rid, attachment_ids=[att])
    monkeypatch.setattr(storage, "_provider", _Holding())
    path = f"/api/clinical-correction-requests/{request_id}/evidence/{att}"
    assert client.get(path, headers=_as("owner_o")).status_code == 200      # not withheld: as before
    db.message_attachments.update_one({"id": att}, {"$set": {"withheld": dict(WITHHELD)}})
    assert client.get(path, headers=_as("owner_o")).status_code == 404


# ---------------- Withholding a sent file ----------------

def test_the_uploader_withholds_a_sent_file_and_readers_see_only_a_placeholder(client, isolated_app_database,
                                                                               recheck_on):
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    made = _withhold(client, ADMIN, att)
    assert made.status_code == 200, made.text
    assert made.json() == {"withheld": True}
    row = db.message_attachments.find_one({"id": att}, {"_id": 0})
    assert row["withheld"]["by"] == "uploader" and row["withheld"]["by_user_id"] == "ma_admin"
    assert isinstance(row["withheld"]["at"], str)
    for reader in (GROOM, ADMIN):
        assert _listed(client, reader, message_id) == [{"id": att, **PLACEHOLDER}]   # never its own name or type
        assert _download(client, reader, message_id, att).status_code == 404
    message = next(m for m in client.get("/api/messages", headers=_headers(*GROOM)).json() if m["id"] == message_id)
    assert message["body"] == "Bring Comet in"                                          # the message stays
    [audit] = _audits(db)
    assert audit["actor_user_id"] == "ma_admin" and audit["barn_id"] == BARN and audit["resource_id"] == message_id
    assert isinstance(audit["ts"], str)                                                # who, and when
    assert audit["metadata"] == {"attachment_id": att, "message_id": message_id, "by": "uploader"}
    assert "pdf" not in str(audit).lower()                                             # nothing of the file's name


def test_barn_management_withholds_someone_elses_file(client, isolated_app_database, recheck_on):
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client, GROOM)
    made = _withhold(client, ADMIN, att)
    assert made.status_code == 200, made.text
    assert db.message_attachments.find_one({"id": att})["withheld"]["by"] == "management"
    assert _audits(db)[0]["metadata"]["by"] == "management"
    assert _listed(client, GROOM, message_id) == [{"id": att, **PLACEHOLDER}]


def test_someone_who_is_neither_uploader_nor_management_cannot_withhold(client, isolated_app_database, recheck_on):
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    refused = _withhold(client, GROOM, att)
    assert refused.status_code == 404, refused.text
    assert "withheld" not in db.message_attachments.find_one({"id": att})
    assert _audits(db) == []


@pytest.mark.parametrize("case", ["unsent", "other-barn", "unknown"])
def test_only_a_sent_file_in_your_barn_can_be_withheld(client, isolated_app_database, recheck_on, case):
    db = isolated_app_database
    _seed(db)
    if case == "unsent":
        att = _uploaded(client)
    else:
        att, _ = _sent_file(client)
        if case == "other-barn":
            db.message_attachments.update_one({"id": att}, {"$set": {"barn_id": "barn_elsewhere"}})
    refused = _withhold(client, ADMIN, "att_missing" if case == "unknown" else att)
    assert refused.status_code == 404, refused.text
    assert db.message_attachments.count_documents({"withheld": {"$exists": True}}) == 0
    assert _audits(db) == []


def test_withholding_again_keeps_the_first_record(client, isolated_app_database, recheck_on):
    db = isolated_app_database
    _seed(db)
    att, _ = _sent_file(client, GROOM)
    assert _withhold(client, GROOM, att).status_code == 200
    first = db.message_attachments.find_one({"id": att})["withheld"]
    again = _withhold(client, ADMIN, att)
    assert again.status_code == 200 and again.json() == {"withheld": True}
    assert db.message_attachments.find_one({"id": att})["withheld"] == first
    assert len(_audits(db)) == 1


def test_without_its_audit_nothing_is_withheld(client, isolated_app_database, recheck_on, monkeypatch):
    from core import audit
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)

    async def unavailable(**kwargs):
        raise audit.AuditUnavailable(kwargs.get("action"))
    monkeypatch.setattr(audit, "record_required", unavailable)
    refused = _withhold(client, ADMIN, att)
    assert refused.status_code == 503, refused.text
    assert "withheld" not in db.message_attachments.find_one({"id": att})
    [listed] = _listed(client, GROOM, message_id)
    assert "withheld" not in listed and listed["filename"] not in ("", PLACEHOLDER["filename"])   # the file itself


# ---------------- Automatic withholding, and the scan gate together ----------------

def test_an_infected_file_is_withheld_automatically(client, isolated_app_database, recheck_on):
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    assert _record(db, att, "infected")
    assert _listed(client, GROOM, message_id) == [{"id": att, **PLACEHOLDER}]
    assert _download(client, GROOM, message_id, att).status_code == 404
    row = db.message_attachments.find_one({"id": att})
    assert row["scan_result"]["scanner"] == "test-stub" and row["scan_result"]["state"] == "infected"   # who, when


def test_with_the_gate_on_files_sent_before_it_stay_open_while_scanned(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setattr(storage, "_provider", VersionedStore())
    _seed(db)
    _switches(monkeypatch)
    files = [_sent_file(client) for _ in range(3)]                   # sent before the gate: no scan state
    _switches(monkeypatch, attachment_scan.GATE)                     # PR B alone: closed until scanned
    assert all(_listed(client, GROOM, m) == [] for _, m in files)
    _switches(monkeypatch, attachment_scan.GATE, RECHECK)            # the combined flow: open while scanned
    for att, message_id in files:
        assert [a["id"] for a in _listed(client, GROOM, message_id)] == [att]
        assert _download(client, GROOM, message_id, att).status_code == 200
    (clean, m1), (unknown, m2), (bad, m3) = files
    assert record_bound_clean(db, clean) and _record(db, unknown, "unavailable") and _record(db, bad, "infected")
    assert [a["id"] for a in _listed(client, GROOM, m1)] == [clean]
    assert [a["id"] for a in _listed(client, GROOM, m2)] == [unknown]          # still being scanned: still open
    assert _download(client, GROOM, m2, unknown).status_code == 200
    assert _listed(client, GROOM, m3) == [{"id": bad, **PLACEHOLDER}]
    assert _download(client, GROOM, m3, bad).status_code == 404


def test_a_new_file_waits_for_a_clean_result(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setattr(storage, "_provider", VersionedStore())
    _seed(db)
    _switches(monkeypatch, attachment_scan.GATE)
    att = _uploaded(client)                                           # new: pending
    _switches(monkeypatch)
    sent = _send(client, _headers(*ADMIN), [att])                    # sent while the gate was off
    message_id = sent.json()["id"]
    _switches(monkeypatch, attachment_scan.GATE, RECHECK)
    assert _listed(client, GROOM, message_id) == []
    assert _download(client, GROOM, message_id, att).status_code == 404
    _set_state(db, att, "unavailable")                                # a new file the scanner couldn't read
    assert _listed(client, GROOM, message_id) == []
    db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": "pending"}})
    assert _record(db, att, "clean") is False                         # B34: an answer not bound to the bytes
    assert _listed(client, GROOM, message_id) == []
    assert record_bound_clean(db, att)
    assert [a["id"] for a in _listed(client, GROOM, message_id)] == [att]


def test_a_withheld_file_is_never_clean_enough_to_send(monkeypatch):
    _switches(monkeypatch, attachment_scan.GATE, RECHECK)
    bound = {"scan_state": "clean", "scan_result": {"evidence": {"bound": True}}}
    assert attachment_scan.is_clean(bound) is True
    assert attachment_scan.is_clean({"scan_state": "clean"}) is False                  # B34: not bound to the bytes
    assert attachment_scan.is_clean({**bound, "withheld": {"at": "2026-12-07T00:00:00+00:00"}}) is False
    _switches(monkeypatch, RECHECK)
    assert attachment_scan.is_clean({"withheld": {"at": "2026-12-07T00:00:00+00:00"}}) is False
    assert attachment_scan.is_clean({}) is True


# ---------------- The participant inbox ----------------

def test_the_participant_conversation_shows_the_placeholder(client, isolated_app_database, monkeypatch):
    from test_participant_inbox_reads import BARN as INBOX_BARN, headers, seed
    db = seed(isolated_app_database)
    entry = {"id": "att-p", "filename": "lameness-notes.pdf", "mime_type": "application/pdf", "byte_size": 1200}
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": [entry]}})
    db.message_attachments.insert_one({**entry, "message_id": "incoming-owner", "barn_id": INBOX_BARN,
                                       "status": "uploaded", "uploader_user_id": "trainer",
                                       "withheld": {"at": "2026-12-07T00:00:00+00:00", "by": "uploader",
                                                    "by_user_id": "trainer"}})

    def shown():
        view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
        assert view.status_code == 200, view.text
        return view.json()["messages"][0]["attachments"]
    _switches(monkeypatch)
    assert shown() == []           # switch off: left out (B4), with no placeholder (that needs the recheck's read)
    _switches(monkeypatch, RECHECK)
    assert shown() == [{"id": "att-p", **PLACEHOLDER}]
    assert "lameness" not in str(shown())


# ---------------- One rule, read the same way by Python and by the database ----------------

ROWS = {
    "no-state": {}, "null-state": {"scan_state": None},
    "clean": {"scan_state": "clean", "scan_result": {"evidence": {"bound": True}}},
    "clean-unbound": {"scan_state": "clean"}, "clean-bound-list": {"scan_state": "clean",
                                                                   "scan_result": {"evidence": {"bound": [True]}}},
    "clean-list": {"scan_state": ["clean"]}, "infected": {"scan_state": "infected"},
    "infected-list": {"scan_state": ["infected"]}, "pending": {"scan_state": "pending"},
    "unavailable": {"scan_state": "unavailable"},
    "legacy-unavailable": {"scan_state": "unavailable", "scan_legacy": True},
    "legacy-list": {"scan_state": "unavailable", "scan_legacy": [True]},
    "legacy-pending": {"scan_state": "pending", "scan_legacy": True},
    "withheld": {"scan_state": "clean", "scan_result": {"evidence": {"bound": True}},
                 "withheld": {"at": "2026-12-07T00:00:00+00:00"}},
    "withheld-null": {"withheld": None}, "withheld-list": {"withheld": []},
}


@pytest.mark.parametrize("switches", [(), (RECHECK,), (attachment_scan.GATE,), (attachment_scan.GATE, RECHECK)],
                         ids=["off", "recheck", "gate", "both"])
def test_the_readable_rule_is_the_same_in_python_and_in_the_database(isolated_app_database, monkeypatch, switches):
    _switches(monkeypatch, *switches)
    db = isolated_app_database
    db.message_attachments.insert_many([{"id": name, "status": "uploaded", **fields} for name, fields in ROWS.items()])

    async def matched():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return {r["id"] for r in await client[db.name].message_attachments.find(
                {"status": "uploaded", **attachment_scan.readable_clause()}, {"_id": 0, "id": 1}).to_list(None)}
        finally:
            client.close()
    in_python = {name for name, fields in ROWS.items() if attachment_scan.readable({"id": name, **fields})}
    assert asyncio.run(matched()) == in_python
    if not switches:   # every file but a withheld one (B4: a withhold outlives the switch)
        assert in_python == set(ROWS) - {"withheld", "withheld-null", "withheld-list"}
    if set(switches) == {RECHECK, attachment_scan.GATE}:
        assert in_python == {"no-state", "clean", "legacy-unavailable"}


# ---------------- Review 1: one decision per file id, however many rows it has ----------------

def _copy(db, attachment_id, **fields):
    """A legacy duplicate row of a sent file (PR B: nothing indexes id)."""
    row = db.message_attachments.find_one({"id": attachment_id}, {"_id": 0})
    db.message_attachments.insert_one({**row, **fields})


def test_an_infected_result_withholds_every_copy_of_a_file(client, isolated_app_database, recheck_on):
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    _copy(db, att)
    assert _record(db, att, "infected")
    assert {r.get("scan_state") for r in db.message_attachments.find({"id": att})} == {"infected"}
    assert _listed(client, GROOM, message_id) == [{"id": att, **PLACEHOLDER}]
    refused = _download(client, GROOM, message_id, att)
    assert refused.status_code == 404 and "pdf" not in refused.text.lower()


def test_a_withheld_copy_withholds_the_file_however_it_is_read(client, isolated_app_database, recheck_on):
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    _copy(db, att, withheld={"at": "2026-12-07T00:00:00+00:00", "by": "management", "by_user_id": "ma_admin"})
    assert _listed(client, GROOM, message_id) == [{"id": att, **PLACEHOLDER}]
    assert _download(client, GROOM, message_id, att).status_code == 404


def test_management_withholds_a_file_that_has_duplicate_rows(client, isolated_app_database, recheck_on):
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client, GROOM)
    _copy(db, att)
    made = _withhold(client, ADMIN, att)
    assert made.status_code == 200, made.text
    assert all("withheld" in r for r in db.message_attachments.find({"id": att}))
    assert len(_audits(db)) == 1
    assert _download(client, ADMIN, message_id, att).status_code == 404


def test_the_participant_conversation_shows_one_placeholder_for_a_file_with_copies(client, isolated_app_database,
                                                                                   recheck_on):
    from test_participant_inbox_reads import BARN as INBOX_BARN, headers, seed
    db = seed(isolated_app_database)
    entry = {"id": "att-p", "filename": "lameness-notes.pdf", "mime_type": "application/pdf", "byte_size": 1200}
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": [entry]}})
    base = {**entry, "message_id": "incoming-owner", "barn_id": INBOX_BARN, "status": "uploaded",
            "uploader_user_id": "trainer"}
    db.message_attachments.insert_many([dict(base), {**base, "scan_state": "infected"}])
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    assert view.json()["messages"][0]["attachments"] == [{"id": "att-p", **PLACEHOLDER}]
    assert "lameness" not in view.text


# ---------------- Review 1: two withholds at once leave one true record ----------------

def test_two_withholds_at_once_record_only_the_one_that_withheld(isolated_app_database, recheck_on, monkeypatch):
    """Both read the file as not yet withheld and both reach the audit; one commits, the other retries, finds it
    withheld, and records nothing. The audit names whoever the row names."""
    from core import attachment_withholding, audit
    db = isolated_app_database
    _seed(db)
    db.message_attachments.insert_one({"id": "att-race", "barn_id": BARN, "status": "uploaded", "message_id": "m-race",
                                       "uploader_user_id": "ma_groom", "filename": "x.pdf"})
    real, waiting = audit.record_required, []

    async def both_reach_the_audit(**kwargs):
        waiting.append(1)
        if len(waiting) <= 2:
            async def both():
                while len(waiting) < 2:
                    await asyncio.sleep(0)
            await asyncio.wait_for(both(), timeout=60)
        return await real(**kwargs)
    monkeypatch.setattr(audit, "record_required", both_reach_the_audit)

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            m = client[db.name]
            people = [{"id": "ma_groom", "role": "groom", "barn_id": BARN},
                      {"id": "ma_admin", "role": "admin", "barn_id": BARN}]
            return await asyncio.gather(*(attachment_withholding.withhold(m, p, "att-race") for p in people))
        finally:
            client.close()
    assert asyncio.run(run()) == [{"withheld": True}, {"withheld": True}]
    row = db.message_attachments.find_one({"id": "att-race"})
    [entry] = _audits(db)
    assert (entry["actor_user_id"], entry["metadata"]["by"]) == (row["withheld"]["by_user_id"], row["withheld"]["by"])


# ---------------- Review 1: the paths no test reached ----------------

def test_the_owner_message_staff_read_shows_the_placeholder(client, isolated_app_database, monkeypatch):
    from test_ordinary_owner_messages import canonical_root, setup, staff_read
    from test_participant_inbox_reads import BARN as INBOX_BARN
    db = setup(isolated_app_database)
    root = canonical_root(client)
    db.messages.update_one({"id": root}, {"$set": {"attachments": [{"id": "held-file"}, {"id": "open-file"}]}})
    base = {"message_id": root, "barn_id": INBOX_BARN, "status": "uploaded", "mime_type": "text/plain", "byte_size": 9}
    db.message_attachments.insert_many([
        {**base, "id": "held-file", "filename": "PRIVATE NAME.txt",
         "withheld": {"at": "2026-12-07T00:00:00+00:00", "by": "uploader", "by_user_id": "trainer"}},
        {**base, "id": "open-file", "filename": "Synthetic.txt"}])
    _switches(monkeypatch, RECHECK)
    result = staff_read(client, root)
    assert result.status_code == 200, result.text
    assert result.json()["messages"][0]["attachments"] == [
        {"id": "held-file", **PLACEHOLDER},
        {"id": "open-file", "filename": "Synthetic.txt", "mime_type": "text/plain", "byte_size": 9}]
    assert "PRIVATE NAME" not in result.text


def test_withheld_correction_evidence_is_a_placeholder_and_never_opened(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    from test_clinical_correction_requests import _Holding, _asked, _for_horse, _injury, _mine, _upload
    from test_clinical_corrections import _as, _seed as hlc_seed
    import storage
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    rid = _injury(client)
    att = _upload(client)
    request_id = _asked(client, rid, attachment_ids=[att])
    from core.clinical_correction_requests import evidence_path
    monkeypatch.setattr(storage, "_provider", _Holding())
    _switches(monkeypatch, RECHECK)
    evidence = evidence_path(request_id, att)
    assert client.get(evidence, headers=_as("owner_o")).status_code == 200
    _copy(db, att, withheld={"at": "2026-12-07T00:00:00+00:00", "by": "uploader", "by_user_id": "owner_o"})
    assert client.get(evidence, headers=_as("owner_o")).status_code == 404
    assert _mine(client)[request_id]["attachments"] == [{"id": att, **PLACEHOLDER}]
    decider = _for_horse(client, "manager")
    shown = {r["id"]: r for r in decider.json()["requests"]}[request_id]["attachments"]
    assert shown == [{"id": att, **PLACEHOLDER}]


# ---------------- Review 2 ----------------

def test_withholding_a_file_with_a_withheld_copy_records_nothing_new(client, isolated_app_database, recheck_on):
    """A file is judged by id: once any copy is withheld, withholding again answers the same and records nothing."""
    db = isolated_app_database
    _seed(db)
    att, _ = _sent_file(client, GROOM)
    earlier = {"at": "2026-12-01T00:00:00+00:00", "by": "management", "by_user_id": "ma_admin"}
    _copy(db, att, withheld=earlier)
    again = _withhold(client, GROOM, att)
    assert again.status_code == 200 and again.json() == {"withheld": True}
    assert _audits(db) == []
    assert [r.get("withheld") for r in db.message_attachments.find({"id": att})].count(earlier) == 1


def test_a_lost_commit_acknowledgement_still_answers_withheld(client, isolated_app_database, recheck_on, monkeypatch):
    """The withholding committed but its acknowledgement was lost (Motor 3.3.1 doesn't retry a commit). The route
    reads the file again and answers what is true, rather than that it couldn't confirm."""
    from pymongo.client_session import ClientSession
    from pymongo.errors import OperationFailure
    db = isolated_app_database
    _seed(db)
    att, message_id = _sent_file(client)
    real, commits = ClientSession._finish_transaction_with_retry, []

    def finish(self, command_name):
        if command_name == "commitTransaction" and not commits:
            commits.append(1)
            real(self, command_name)                                       # the commit lands
            raise OperationFailure("synthetic shutdown after the commit", 91, {})   # and its answer is lost
        return real(self, command_name)
    monkeypatch.setattr(ClientSession, "_finish_transaction_with_retry", finish)
    made = _withhold(client, ADMIN, att)
    assert made.status_code == 200 and made.json() == {"withheld": True}, made.text
    assert "withheld" in db.message_attachments.find_one({"id": att})
    assert len(_audits(db)) == 1
    assert _listed(client, GROOM, message_id) == [{"id": att, **PLACEHOLDER}]


def test_a_withholding_that_did_not_commit_answers_that_it_is_unconfirmed(client, isolated_app_database, recheck_on,
                                                                          monkeypatch):
    from pymongo.client_session import ClientSession
    from pymongo.errors import OperationFailure
    db = isolated_app_database
    _seed(db)
    att, _ = _sent_file(client)
    real = ClientSession._finish_transaction_with_retry

    def finish(self, command_name):
        if command_name == "commitTransaction":
            real(self, "abortTransaction")              # the server aborts it, as a conflict does: no locks left held
            raise OperationFailure("synthetic conflict at commit", 112, {"errorLabels": ["TransientTransactionError"]})
        return real(self, command_name)
    monkeypatch.setattr(ClientSession, "_finish_transaction_with_retry", finish)
    refused = _withhold(client, ADMIN, att)
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "WITHHOLD_UNCONFIRMED"
    monkeypatch.setattr(ClientSession, "_finish_transaction_with_retry", real)
    assert "withheld" not in db.message_attachments.find_one({"id": att})


def test_the_owner_message_staff_read_judges_a_file_by_id(client, isolated_app_database, monkeypatch):
    from test_ordinary_owner_messages import canonical_root, setup, staff_read
    from test_participant_inbox_reads import BARN as INBOX_BARN
    db = setup(isolated_app_database)
    root = canonical_root(client)
    db.messages.update_one({"id": root}, {"$set": {"attachments": [{"id": "two-copies"}]}})
    base = {"id": "two-copies", "message_id": root, "barn_id": INBOX_BARN, "status": "uploaded",
            "filename": "PRIVATE NAME.txt", "mime_type": "text/plain", "byte_size": 9}
    db.message_attachments.insert_many([{**base, "scan_state": "clean"}, {**base, "scan_state": "infected"}])
    _switches(monkeypatch, RECHECK)
    result = staff_read(client, root)
    assert result.status_code == 200, result.text
    assert result.json()["messages"][0]["attachments"] == [{"id": "two-copies", **PLACEHOLDER}]
    assert "PRIVATE NAME" not in result.text


def test_a_scan_answer_reaches_every_pending_copy(isolated_app_database, monkeypatch):
    _switches(monkeypatch)   # 4972799313: never the switches of the shell it runs in
    db = isolated_app_database
    db.message_attachments.insert_many([{"id": "f-two", "status": "uploaded", "scan_state": "pending"}
                                        for _ in range(2)])
    assert _record(db, "f-two", "clean")
    assert [r["scan_state"] for r in db.message_attachments.find({"id": "f-two"})] == ["clean", "clean"]


def test_the_participant_conversation_reads_every_copy_of_a_file_before_it_judges_them(client, isolated_app_database,
                                                                                       monkeypatch):
    """4972799303: copies of one file are judged by id after every copy is read. Fifty-one copies of one file (fifty
    still pending, one sent before the gate) must not push another file out of the conversation, and a withheld copy
    still withholds its file."""
    from test_participant_inbox_reads import BARN as INBOX_BARN, headers, seed
    _switches(monkeypatch, RECHECK, attachment_scan.GATE)
    db = seed(isolated_app_database)
    files = [{"id": i, "filename": f"{i}.pdf", "mime_type": "application/pdf", "byte_size": 10}
             for i in ("a", "b", "c")]
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": files}})
    base = {"message_id": "incoming-owner", "barn_id": INBOX_BARN, "status": "uploaded"}
    a, b, c = ({**base, **f} for f in files)
    db.message_attachments.insert_many([*({**a, "scan_state": "pending"} for _ in range(50)), dict(a), dict(b), dict(c),
                                        {**c, "withheld": {"at": "2026-12-18T00:00:00+00:00", "by": "management"}}])
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    assert view.json()["messages"][0]["attachments"] == [files[0], files[1], {"id": "c", **PLACEHOLDER}]


# ---------------- Review 3: reading back after a failed transaction ----------------

def _commit_aborts(monkeypatch):
    from pymongo.client_session import ClientSession
    from pymongo.errors import OperationFailure
    real = ClientSession._finish_transaction_with_retry

    def finish(self, command_name):
        if command_name == "commitTransaction":
            real(self, "abortTransaction")
            raise OperationFailure("synthetic conflict at commit", 112, {"errorLabels": ["TransientTransactionError"]})
        return real(self, command_name)
    monkeypatch.setattr(ClientSession, "_finish_transaction_with_retry", finish)


def test_a_store_error_before_the_permission_check_never_answers_withheld(client, isolated_app_database,
                                                                          recheck_on, monkeypatch):
    """Someone who may not withhold the file learns nothing from a store error: not that it is withheld."""
    from pymongo.errors import OperationFailure
    from core import attachment_withholding
    db = isolated_app_database
    _seed(db)
    att, _ = _sent_file(client)
    assert _withhold(client, ADMIN, att).status_code == 200

    async def broken(*args, **kwargs):
        raise OperationFailure("synthetic store error", 50, {})
    monkeypatch.setattr(attachment_withholding, "_manages", broken)
    answer = _withhold(client, GROOM, att)                         # neither the uploader nor management
    assert answer.status_code == 503 and answer.json()["detail"]["code"] == "WITHHOLD_UNCONFIRMED", answer.text


def test_an_infected_file_whose_withholding_did_not_commit_is_not_reported_withheld(client, isolated_app_database,
                                                                                    recheck_on, monkeypatch):
    """Infected is withheld for readers, but a manual withholding records who and when: if that didn't commit, the
    answer says so."""
    db = isolated_app_database
    _seed(db)
    att, _ = _sent_file(client)
    assert _record(db, att, "infected")
    _commit_aborts(monkeypatch)
    answer = _withhold(client, ADMIN, att)
    assert answer.status_code == 503 and answer.json()["detail"]["code"] == "WITHHOLD_UNCONFIRMED", answer.text
    assert "withheld" not in db.message_attachments.find_one({"id": att}) and _audits(db) == []


def test_an_infected_file_the_recheck_holds_cannot_be_cited_as_evidence(client, isolated_app_database, monkeypatch):
    """A send's own filter (clean_clause) refuses an infected file with the recheck on, the scan gate off."""
    from core import hlc_features
    from test_clinical_correction_requests import _ask, _injury, _typed, _upload
    from test_clinical_corrections import _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    rid = _injury(client)
    att = _upload(client)
    assert _record(db, att, "infected")
    _switches(monkeypatch, RECHECK)
    refused = _ask(client, **_typed(rid, attachment_ids=[att]))
    assert refused.status_code == 422, refused.text
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None


def test_a_file_with_a_withheld_record_cannot_be_cited_as_evidence(client, isolated_app_database, monkeypatch):
    """Review 4: clean_clause's other half. A row that carries a withheld record (say, an unsent copy of a file
    withheld elsewhere) is refused by a send's own filter too."""
    from core import hlc_features
    from test_clinical_correction_requests import _ask, _injury, _typed, _upload
    from test_clinical_corrections import _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    rid = _injury(client)
    att = _upload(client)
    db.message_attachments.update_one({"id": att}, {"$set": {
        "withheld": {"at": "2026-12-07T00:00:00+00:00", "by": "management", "by_user_id": "manager"}}})
    _switches(monkeypatch, RECHECK)
    refused = _ask(client, **_typed(rid, attachment_ids=[att]))
    assert refused.status_code == 422, refused.text
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None


@pytest.mark.parametrize("switches", [(RECHECK,), (RECHECK, attachment_scan.GATE), ()],
                         ids=["recheck", "both", "off"])
def test_a_withheld_file_named_as_correction_evidence_is_told_it_was_withheld(client, isolated_app_database,
                                                                              monkeypatch, switches):
    """The lead on #2110: a withheld file the owner names is told so, not that it is missing or already used (nor,
    with the gate on, that it hasn't passed its check: withheld, it never will be attached). A missing file is the
    problem to tell first, and is told as before."""
    from core import hlc_features
    from core.clinical_correction_requests import FILE_WITHHELD, FILES_NOT_USABLE
    from test_clinical_correction_requests import _ask, _injury, _typed, _upload
    from test_clinical_corrections import _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    db = isolated_app_database
    hlc_seed(db)
    rid = _injury(client)
    att = _upload(client)
    db.message_attachments.update_one({"id": att}, {"$set": {"withheld": dict(WITHHELD)}})
    _switches(monkeypatch, *switches)
    refused = _ask(client, **_typed(rid, attachment_ids=[att]))
    assert refused.status_code == 422 and refused.json()["detail"] == FILE_WITHHELD, refused.text
    assert db.message_attachments.find_one({"id": att}).get("correction_request_id") is None
    for named in (["att-missing"], [att, "att-missing"]):
        missing = _ask(client, **_typed(rid, attachment_ids=named))
        assert missing.status_code == 422 and missing.json()["detail"] == FILES_NOT_USABLE, missing.text


def test_a_retry_checks_permission_afresh_before_any_read_back(client, isolated_app_database, recheck_on, monkeypatch):
    """Review 4: a manager allowed on the first attempt, then a store error on the retry's permission check, gets
    503, not the first attempt's leave to read the file back."""
    from pymongo.errors import OperationFailure
    from core import attachment_withholding, audit
    db = isolated_app_database
    _seed(db)
    att, _ = _sent_file(client, GROOM)
    checks, audits = [], []

    async def manages(*args, **kwargs):
        checks.append(1)
        if len(checks) > 1:
            raise OperationFailure("synthetic store error", 50, {})
        return True

    async def conflicted(**kwargs):
        audits.append(1)
        withheld = {"at": "2026-12-07T00:00:00+00:00", "by": "uploader", "by_user_id": "ma_groom"}
        db.message_attachments.update_one({"id": att}, {"$set": {"withheld": withheld}})
        raise OperationFailure("synthetic conflict", 112, {"errorLabels": ["TransientTransactionError"]})
    monkeypatch.setattr(attachment_withholding, "_manages", manages)
    monkeypatch.setattr(audit, "record_required", conflicted)
    answer = _withhold(client, ADMIN, att)
    assert len(checks) == 2 and len(audits) == 1
    assert answer.status_code == 503 and answer.json()["detail"]["code"] == "WITHHOLD_UNCONFIRMED", answer.text
