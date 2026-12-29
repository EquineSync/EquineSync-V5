"""FF-31-R002 PR C, B34 controls (#1701 7521004105): a final scan verdict binds to the exact bytes scanned. Dormant.

The API hashes the exact byte stream it submits for a verdict (lowercase SHA-256 of what it read from the store) and a
clean verdict is final only when it is bound to that submission and the file's retained object is still the one
submitted: same key and version. Each case records its final-byte evidence and whether it is eligible for retention:
- a match: bound, kept as evidence, eligible where the store names versions;
- an upload-declared SHA-256 or the store's ETag alone: not evidence;
- missing evidence: not final;
- changed bytes: the scanner saw other bytes, or the object changed before the verdict: not final;
- a stale verdict after replacement: a clean file whose object is replaced is clean no more;
- a mismatched object or version, identical content under another version or another file included: not the file.
Infected withholding, manual withholding, legacy reads during scans and the new-file clean gate carry forward
(test_ff31_r002_read_recheck.py). Real Mongo, the app's routes, a synthetic in-memory store; nothing is scanned.
"""
from __future__ import annotations

import asyncio
import hashlib
import os

import motor.motor_asyncio
import pytest

import storage
from core import attachment_scan
from core import attachment_scan_evidence as evidence
from ff31_scan_store import PDF, VersionedStore, record_bound_clean
from test_ff31_r002_withheld_placeholder import PLACEHOLDER
from test_ff31_r002_read_recheck import RECHECK, _switches
from test_ff31_r002_scan_gate import ADMIN, GROOM, _download, _listed, _uploaded
from test_message_attachment_confirm_bind import _headers, _seed

SHA = hashlib.sha256(PDF).hexdigest()


@pytest.fixture
def both_on(monkeypatch):
    _switches(monkeypatch, RECHECK, attachment_scan.GATE)


@pytest.fixture
def store(monkeypatch):
    s = VersionedStore()
    monkeypatch.setattr(storage, "_provider", s)
    return s


def _run(db, fn):
    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(client[db.name])
        finally:
            client.close()
    return asyncio.run(go())


def _ready(client, db, store, data=PDF, seed=True):
    """A confirmed file, not yet sent (with the gate on it can't be until it is clean), its bytes in the store under
    the key its intent was given."""
    if seed:
        _seed(db)
    att = _uploaded(client)
    key = db.message_attachments.find_one({"id": att})["storage_key"]
    store.put(key, data)
    return att, key


def _send(client, att):
    return client.post("/api/messages", headers=_headers(*ADMIN),
                       json={"to_user_id": "ma_groom", "subject": "Farrier Friday", "body": "Bring Comet in",
                             "attachment_ids": [att]})


def _sent(client, att):
    sent = _send(client, att)
    assert sent.status_code == 200, sent.text
    return sent.json()["id"]


def _submit(db, att):
    return _run(db, lambda m: evidence.submit(m, att))


def _verdict(db, att, state="clean", **kwargs):
    return _run(db, lambda m: attachment_scan.record_result(m, att, state=state, scanner="test-stub", **kwargs))


def _row(db, att):
    return db.message_attachments.find_one({"id": att}, {"_id": 0})


def _refused(db, att, reason):
    row = _row(db, att)
    last = row["scan_verdicts"][-1]
    assert row["scan_state"] == "pending" and last["state"] == "clean"
    assert last["evidence"]["bound"] is False and last["evidence"]["reason"] == reason
    assert last["evidence"]["retention_eligible"] is False
    return last["evidence"]


# ---------------- A match ----------------

def test_a_clean_verdict_on_the_submitted_bytes_is_bound_and_kept_as_evidence(client, isolated_app_database, both_on,
                                                                              store):
    db = isolated_app_database
    att, key = _ready(client, db, store)
    assert _send(client, att).status_code == 422                             # a new file waits for a clean result
    sub = _submit(db, att)
    assert sub["sha256"] == SHA and store.reads == [key]                     # the API hashed what it read itself
    assert _verdict(db, att, submission_id=sub["submission_id"], scanned_sha256=SHA.upper()) is True
    row = _row(db, att)
    ev = row["scan_result"]["evidence"]
    assert row["scan_state"] == "clean" and ev["bound"] is True and ev["reason"] is None
    assert (ev["sha256"], ev["storage_key"], ev["storage_version"], ev["byte_size"]) == (SHA, key, "v1", len(PDF))
    assert ev["retention_eligible"] is True and ev["identity_kind"] == "version"
    assert row["scan_result"].get("sha256") == SHA  # digest read by the day-90 retention consumer
    assert db.attachment_scan_submissions.count_documents({"attachment_id": att}) == 1
    assert _download(client, ADMIN, _sent(client, att), att).status_code == 200


# ---------------- Not evidence ----------------

@pytest.mark.parametrize("claim,reason", [("declared-sha256", "declared_hash_only"), ("store-etag", "declared_hash_only"),
                                          ("nothing", "missing_evidence")])
def test_a_verdict_without_the_apis_own_hash_of_the_bytes_is_not_final(client, isolated_app_database, both_on, store,
                                                                       claim, reason):
    db = isolated_app_database
    att, key = _ready(client, db, store)
    etag = store.objects[key][-1]["etag"].strip('"')
    kwargs = {"declared-sha256": {"scanned_sha256": SHA}, "store-etag": {"scanned_sha256": etag}, "nothing": {}}[claim]
    assert _verdict(db, att, **kwargs) is False
    _refused(db, att, reason)
    assert _send(client, att).status_code == 422


# ---------------- Changed bytes ----------------

@pytest.mark.parametrize("change,reason", [("the-scanner-saw-other-bytes", "hash_mismatch"),
                                           ("the-object-changed-before-the-verdict", "object_changed")])
def test_changed_bytes_are_never_final(client, isolated_app_database, both_on, store, change, reason):
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    kwargs = {"submission_id": sub["submission_id"]}
    if change == "the-scanner-saw-other-bytes":
        kwargs["scanned_sha256"] = hashlib.sha256(b"other bytes").hexdigest()
    else:
        store.put(key, PDF + b"tampered")
    assert _verdict(db, att, **kwargs) is False
    ev = _refused(db, att, reason)
    assert ev["sha256"] == SHA and ev["submission_id"] == sub["submission_id"]
    assert _send(client, att).status_code == 422


# ---------------- A stale verdict after replacement ----------------

def test_a_clean_verdict_goes_stale_when_its_object_is_replaced(client, isolated_app_database, both_on, store):
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True
    msg = _sent(client, att)
    assert _download(client, ADMIN, msg, att).status_code == 200
    store.put(key, b"%PDF-1.4 replaced\n")
    assert _download(client, ADMIN, msg, att).status_code == 404
    row = _row(db, att)
    assert row["scan_state"] == "pending" and row["scan_stale"]["reason"] == "object_changed"
    assert row["scan_stale"]["evidence"]["sha256"] == SHA and row["scan_stale"]["evidence"]["storage_version"] == "v1"
    assert row["scan_stale"]["evidence"]["retention_eligible"] is False      # the bytes it vouched for are gone
    # Review 5 (D5): the file's own evidence says so too, so nothing reading it later takes it as current.
    assert row["scan_result"]["evidence"]["retention_eligible"] is False
    assert row["scan_result"]["evidence"]["stale"] is True
    assert "sha256" not in row["scan_result"]   # the day-90 retention reader finds no digest to act on
    assert _download(client, ADMIN, msg, att).status_code == 404            # and stays closed until scanned again


def test_a_clean_state_with_no_bound_evidence_is_not_clean(client, isolated_app_database, both_on, store):
    """A clean state written before the binding (or straight into the database) is no verdict on these bytes: it is
    neither sendable nor readable, in Python or in the database."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": "clean"}})
    row = _row(db, att)
    assert not attachment_scan.is_clean(row) and not attachment_scan.readable(row)
    assert _send(client, att).status_code == 422
    assert db.message_attachments.count_documents({"id": att, **attachment_scan.clean_clause()}) == 0
    assert db.message_attachments.count_documents({"id": att, **attachment_scan.readable_clause()}) == 0


# ---------------- A mismatched object or version ----------------

@pytest.mark.parametrize("versioned", [True, False], ids=["versioned-store", "unversioned-store"])
def test_identical_bytes_under_another_version_are_not_the_object_scanned(client, isolated_app_database, both_on,
                                                                          monkeypatch, versioned):
    db = isolated_app_database
    store = VersionedStore(versioned=versioned)
    monkeypatch.setattr(storage, "_provider", store)
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    store.put(key, PDF)                                                       # the same bytes, uploaded again
    assert store.objects[key][0]["etag"] == store.objects[key][1]["etag"]   # the ETag can't tell them apart
    assert _verdict(db, att, submission_id=sub["submission_id"], scanned_sha256=SHA) is False
    assert _refused(db, att, "object_changed")["sha256"] == SHA


def test_a_submission_for_one_file_never_clears_another_with_identical_bytes(client, isolated_app_database, both_on,
                                                                             store):
    db = isolated_app_database
    first, _key = _ready(client, db, store)
    second, _key2 = _ready(client, db, store, seed=False)
    sub = _submit(db, first)
    assert _verdict(db, second, submission_id=sub["submission_id"], scanned_sha256=SHA) is False
    _refused(db, second, "other_file")
    assert _send(client, second).status_code == 422


# ---------------- Retention eligibility without store versions ----------------

def test_without_store_versions_a_bound_verdict_is_not_retention_eligible(client, isolated_app_database, both_on,
                                                                          monkeypatch):
    db = isolated_app_database
    store = VersionedStore(versioned=False)
    monkeypatch.setattr(storage, "_provider", store)
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True
    ev = _row(db, att)["scan_result"]["evidence"]
    assert ev["bound"] is True and ev["identity_kind"] == "etag_modified_size" and ev["retention_eligible"] is False
    assert "sha256" not in _row(db, att)["scan_result"]   # never final-byte evidence, so no digest for retention
    assert _download(client, ADMIN, _sent(client, att), att).status_code == 200


# ---------------- A store that can't read, the switch off, and carried-forward withholding ----------------

def test_a_store_that_cannot_read_makes_no_submission(client, isolated_app_database, both_on, monkeypatch):
    db = isolated_app_database
    monkeypatch.setattr(storage, "_provider", storage.LocalDevStorage())
    _seed(db)
    att = _uploaded(client)
    assert _submit(db, att) is None
    assert db.attachment_scan_submissions.count_documents({}) == 0


def test_with_the_recheck_off_a_clean_verdict_needs_no_submission(client, isolated_app_database, monkeypatch, store):
    """PR B alone (the gate) records a clean answer as before; the binding is part of the recheck switch."""
    db = isolated_app_database
    _switches(monkeypatch, attachment_scan.GATE)
    att, key = _ready(client, db, store)
    assert _verdict(db, att) is True and _row(db, att)["scan_state"] == "clean"
    assert _download(client, ADMIN, _sent(client, att), att).status_code == 200


def test_an_infected_verdict_withholds_with_or_without_evidence(client, isolated_app_database, both_on, store):
    db = isolated_app_database
    att, key = _ready(client, db, store)
    assert _verdict(db, att, state="infected") is True
    row = _row(db, att)
    assert row["scan_state"] == "infected" and attachment_scan.withheld(row)
    assert _send(client, att).status_code == 422


# ---------------- Every reader sees a bound clean file, and no unbound one ----------------

BOUND = {"scan_state": "clean", "scan_result": {"evidence": {"bound": True}}}


def test_the_participant_conversation_shows_a_bound_clean_file_only(client, isolated_app_database, both_on):
    from test_participant_inbox_reads import BARN as INBOX_BARN, headers, seed
    db = seed(isolated_app_database)
    bound = {"id": "att-bound", "filename": "farrier-note.pdf", "mime_type": "application/pdf", "byte_size": 1200}
    unbound = {"id": "att-unbound", "filename": "other-note.pdf", "mime_type": "application/pdf", "byte_size": 900}
    db.messages.update_one({"id": "incoming-owner"}, {"$set": {"attachments": [bound, unbound]}})
    base = {"message_id": "incoming-owner", "barn_id": INBOX_BARN, "status": "uploaded", "uploader_user_id": "trainer"}
    db.message_attachments.insert_many([{**bound, **base, **BOUND}, {**unbound, **base, "scan_state": "clean"}])
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    assert view.json()["messages"][0]["attachments"] == [bound]


def test_the_owner_message_staff_read_shows_a_bound_clean_file_only(client, isolated_app_database, both_on):
    from test_ordinary_owner_messages import canonical_root, setup, staff_read
    from test_participant_inbox_reads import BARN as INBOX_BARN
    db = setup(isolated_app_database)
    root = canonical_root(client)
    db.messages.update_one({"id": root}, {"$set": {"attachments": [{"id": "bound-file"}, {"id": "unbound-file"}]}})
    base = {"message_id": root, "barn_id": INBOX_BARN, "status": "uploaded", "mime_type": "text/plain", "byte_size": 9}
    db.message_attachments.insert_many([{**base, "id": "bound-file", "filename": "Synthetic.txt", **BOUND},
                                        {**base, "id": "unbound-file", "filename": "Other.txt", "scan_state": "clean"}])
    result = staff_read(client, root)
    assert result.status_code == 200, result.text
    assert result.json()["messages"][0]["attachments"] == [
        {"id": "bound-file", "filename": "Synthetic.txt", "mime_type": "text/plain", "byte_size": 9}]


# ---------------- Review 5: a clean state from before the binding, and every verdict recorded ----------------

def test_a_file_found_clean_under_the_gate_alone_opens_again_once_a_bound_verdict_lands(client, isolated_app_database,
                                                                                         monkeypatch, store):
    """D1: a file recorded clean under PR B alone has no evidence, so once the recheck is on it is not clean. A bound
    verdict for it must land, or it stays closed for good."""
    db = isolated_app_database
    _switches(monkeypatch, attachment_scan.GATE)
    att, key = _ready(client, db, store)
    assert _verdict(db, att) is True                                          # PR B alone: no submission needed
    msg = _sent(client, att)
    _switches(monkeypatch, RECHECK, attachment_scan.GATE)
    assert _download(client, ADMIN, msg, att).status_code == 404              # clean, but bound to nothing
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"], scanned_sha256=SHA) is True
    ev = _row(db, att)["scan_result"]["evidence"]
    assert ev["bound"] is True and ev["submission_id"] == sub["submission_id"]
    assert _download(client, ADMIN, msg, att).status_code == 200


def test_a_bound_verdict_on_a_newer_submission_replaces_one_on_an_earlier_object(client, isolated_app_database,
                                                                                both_on, store):
    """D1: the object was replaced before anyone read it, so the file is still clean on its old evidence. A bound
    verdict on the replacement lands; the old submission's verdict can't come back."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    first = _submit(db, att)
    assert _verdict(db, att, submission_id=first["submission_id"]) is True
    store.put(key, b"%PDF-1.4 replaced\n")
    second = _submit(db, att)
    assert _verdict(db, att, submission_id=first["submission_id"]) is False   # not the object retained now
    assert _verdict(db, att, submission_id=second["submission_id"]) is True
    ev = _row(db, att)["scan_result"]["evidence"]
    assert (ev["submission_id"], ev["storage_version"], ev["bound"]) == (second["submission_id"], "v2", True)
    assert _download(client, ADMIN, _sent(client, att), att).status_code == 200


@pytest.mark.parametrize("evidence_for", ["the-replacement", "nothing"])
def test_an_infected_verdict_closes_a_clean_file(client, isolated_app_database, both_on, store, evidence_for):
    """D3: infected always closes, a file already clean and sent included; its readers see the placeholder."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    first = _submit(db, att)
    assert _verdict(db, att, submission_id=first["submission_id"]) is True
    msg = _sent(client, att)
    store.put(key, b"%PDF-1.4 replaced with something worse\n")
    kwargs = {"submission_id": _submit(db, att)["submission_id"]} if evidence_for == "the-replacement" else {}
    assert _verdict(db, att, state="infected", **kwargs) is True
    row = _row(db, att)
    assert row["scan_state"] == "infected" and attachment_scan.withheld(row)
    assert row["scan_verdicts"][-1]["state"] == "infected"
    assert _listed(client, GROOM, msg) == [{"id": att, **PLACEHOLDER}]
    assert _download(client, GROOM, msg, att).status_code == 404


def test_every_verdict_under_the_recheck_is_recorded_whether_or_not_it_moves_the_file(client, isolated_app_database,
                                                                                     both_on, store):
    """D3: an unavailable answer after a clean one is recorded and changes nothing; a clean answer after an infected
    one is recorded and changes nothing."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True
    before = _row(db, att)
    assert _verdict(db, att, state="unavailable", at="2026-12-08T11:00:00+00:00") is False
    row = _row(db, att)
    assert row["scan_state"] == "clean" and row["scan_result"] == before["scan_result"]
    assert [v["state"] for v in row["scan_verdicts"]] == ["clean", "unavailable"]
    assert _download(client, ADMIN, _sent(client, att), att).status_code == 200
    bad, _key = _ready(client, db, store, seed=False)
    assert _verdict(db, bad, state="infected") is True
    assert _verdict(db, bad, submission_id=_submit(db, bad)["submission_id"]) is False    # infected is final
    row = _row(db, bad)
    assert row["scan_state"] == "infected" and [v["state"] for v in row["scan_verdicts"]] == ["infected", "clean"]


def test_a_send_checks_that_the_object_is_still_the_one_scanned(client, isolated_app_database, both_on, store):
    """D3: replaced but not yet scanned again: a send stats the object, so a replacement is never published."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True
    store.put(key, b"%PDF-1.4 replaced\n")
    refused = _send(client, att)
    assert refused.status_code == 422 and refused.json()["detail"] == attachment_scan.NOT_CLEAN, refused.text
    row = _row(db, att)
    assert row["message_id"] is None and row["scan_state"] == "pending"
    assert row["scan_stale"]["reason"] == "object_changed" and row["scan_stale"]["current_version"] == "v2"
    assert db.messages.count_documents({}) == 0


def _hlc(db, monkeypatch):
    from core import hlc_features
    from test_clinical_corrections import _seed as hlc_seed
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    hlc_seed(db)


@pytest.mark.parametrize("state", ["pending", "clean-unbound", "replaced", "replaced-repeated"])
def test_correction_evidence_that_is_not_clean_under_both_switches_is_told_so(client, isolated_app_database, both_on,
                                                                              store, monkeypatch, state):
    """D7: the owner's own file, not clean only for its scan, is "not clean", not "not found". D3: a replaced object
    is found at the claim, as at a message send. 4972799289: one file named more times than the limit is still one
    file, so its object is checked too, never claimed on its old verdict."""
    from test_clinical_correction_requests import _ask, _injury, _typed, _upload
    db = isolated_app_database
    _hlc(db, monkeypatch)
    rid = _injury(client)
    att = _upload(client)
    if state == "clean-unbound":
        db.message_attachments.update_one({"id": att}, {"$set": {"scan_state": "clean"}})
    elif state.startswith("replaced"):
        assert record_bound_clean(db, att)
        store.put(_row(db, att)["storage_key"], b"%PDF-1.4 replaced\n")
    named = [att] * 6 if state == "replaced-repeated" else [att]   # six times: one more than the limit of five
    refused = _ask(client, **_typed(rid, attachment_ids=named))
    assert refused.status_code == 422 and refused.json()["detail"] == attachment_scan.NOT_CLEAN, refused.text
    assert _row(db, att).get("correction_request_id") is None
    if state == "clean-unbound":   # refused, but left as PR B recorded it: the recheck may yet be switched off
        assert _row(db, att)["scan_state"] == "clean" and "scan_stale" not in _row(db, att)


# ---------------- Review 5: a read judging old evidence, a suspended version, copies on other keys ----------------

class _LandsMidCheck(VersionedStore):
    """A store whose next stat lets something else happen while the caller waits for it."""

    landing = None

    async def stat(self, key):
        answer = await super().stat(key)
        landing, self.landing = self.landing, None
        if landing:
            await landing()
        return answer


def test_a_read_never_marks_stale_a_verdict_that_landed_while_it_checked_the_old_one(client, isolated_app_database,
                                                                                     both_on, monkeypatch):
    """D4 (E24): the read judged the file's first evidence and found it stale; meanwhile a verdict on the replacement
    landed. The read's stale mark must not reach the newer verdict."""
    db = isolated_app_database
    store = _LandsMidCheck()
    monkeypatch.setattr(storage, "_provider", store)
    att, key = _ready(client, db, store)
    first = _submit(db, att)
    assert _verdict(db, att, submission_id=first["submission_id"]) is True
    judged = _row(db, att)
    store.put(key, b"%PDF-1.4 replaced\n")
    second = _submit(db, att)

    async def check(m):
        async def lands():   # what a bound verdict on the replacement writes
            await m.message_attachments.update_many({"id": att}, {"$set": {
                "scan_result.evidence.submission_id": second["submission_id"],
                "scan_result.evidence.storage_version": "v2"}})
        store.landing = lands
        return await evidence.still_bound(m, judged)
    assert _run(db, check) is False                                           # the read it judged is refused
    row = _row(db, att)
    assert row["scan_state"] == "clean" and "scan_stale" not in row
    assert row["scan_result"]["evidence"]["submission_id"] == second["submission_id"]


def test_a_version_id_of_null_names_no_version(client, isolated_app_database, both_on, monkeypatch):
    """D6: S3 answers VersionId "null" for an object written while versioning was suspended. That is no version."""
    stat = {"exists": True, "size": 3, "etag": '"e"', "version_id": "null", "last_modified": "2026-12-08T10:00:01+00:00"}
    assert evidence.identity(stat) == ("etag_modified_size", '"e"|2026-12-08T10:00:01+00:00|3')

    class Suspended(VersionedStore):
        async def stat(self, key):
            answer = await super().stat(key)
            return {**answer, "version_id": "null"} if answer.get("exists") else answer
    db = isolated_app_database
    store = Suspended(versioned=False)
    monkeypatch.setattr(storage, "_provider", store)
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    ev = _row(db, att)["scan_result"]["evidence"]
    assert ev["identity_kind"] == "etag_modified_size" and ev["retention_eligible"] is False


def test_copies_on_different_keys_are_submitted_and_bound_one_at_a_time(client, isolated_app_database, both_on,
                                                                         store):
    """D9 (A14): a submission names the copy it read; a verdict on it moves only the copies on that object."""
    db = isolated_app_database
    att, k1 = _ready(client, db, store)
    k2 = k1 + "-copy"
    db.message_attachments.insert_one({**_row(db, att), "storage_key": k2})
    store.put(k2, b"%PDF-1.4 another copy\n")
    assert _submit(db, att) is None                                           # which copy? the caller must say
    sub = _run(db, lambda m: evidence.submit(m, att, storage_key=k1))
    assert sub["sha256"] == SHA
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True
    assert {r["storage_key"]: r["scan_state"] for r in db.message_attachments.find({"id": att})} == {
        k1: "clean", k2: "pending"}


def test_a_copy_whose_evidence_names_another_key_goes_stale(client, isolated_app_database, both_on, store):
    """D9: a copy is judged on its own key, never on the key its evidence names."""
    db = isolated_app_database
    att, k1 = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    k2 = k1 + "-copy"
    db.message_attachments.insert_one({**_row(db, att), "storage_key": k2})   # carries the first copy's evidence
    store.put(k2, PDF)
    copy = db.message_attachments.find_one({"id": att, "storage_key": k2}, {"_id": 0})
    assert _run(db, lambda m: evidence.still_bound(m, copy)) is False
    assert db.message_attachments.find_one({"id": att, "storage_key": k2})["scan_state"] == "pending"
    assert db.message_attachments.find_one({"id": att, "storage_key": k1})["scan_state"] == "clean"


def test_a_store_that_cannot_answer_while_a_verdict_is_bound_binds_nothing(client, isolated_app_database, both_on,
                                                                          store, monkeypatch):
    """E15: an outage is not a changed object, and the evidence says which it was."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)

    async def outage(key):
        raise RuntimeError("synthetic store outage")
    monkeypatch.setattr(store, "stat", outage)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is False
    _refused(db, att, "store_unavailable")


def test_an_empty_object_is_hashed_not_refused_for_its_size(client, isolated_app_database, both_on, store):
    db = isolated_app_database
    att, key = _ready(client, db, store, data=b"")
    sub = _submit(db, att)
    assert sub is not None and sub["data"] == b"" and sub["sha256"] == hashlib.sha256(b"").hexdigest()


# ---------------- Review 5: the bytes served are the version checked ----------------

@pytest.mark.parametrize("versioned", [True, False], ids=["versioned-store", "unversioned-store"])
def test_a_download_link_is_pinned_to_the_version_scanned_where_the_store_keeps_versions(
        client, isolated_app_database, both_on, monkeypatch, versioned):
    """D2: the signed link names the version the verdict was bound to. A store with no versions has none to name: its
    link reads whatever the key holds when it is followed (documented in core/attachment_scan_evidence.py)."""
    db = isolated_app_database
    store = VersionedStore(versioned=versioned)
    monkeypatch.setattr(storage, "_provider", store)
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    opened = _download(client, ADMIN, _sent(client, att), att)
    assert opened.status_code == 200, opened.text
    pinned = "&versionId=v1" if versioned else ""
    assert opened.json()["url"] == f"https://store.example.test/{key}?signed{pinned}"


class _ReplacedMidRead(VersionedStore):
    """The object is replaced after a read has checked it and before its bytes are fetched."""

    armed = False

    async def fetch(self, key, version_id=None):
        if self.armed:
            self.armed = False
            self.put(key, b"%PDF-1.4 replaced mid-read\n")
        return await super().fetch(key, version_id=version_id)


def _correction_evidence(client, db, monkeypatch):
    """A correction request holding one bound clean file (both switches on). Returns (its evidence path, the file)."""
    from core.clinical_correction_requests import evidence_path
    from test_clinical_correction_requests import _asked, _injury, _upload
    _hlc(db, monkeypatch)
    rid = _injury(client)
    att = _upload(client)
    assert record_bound_clean(db, att)
    return evidence_path(_asked(client, rid, attachment_ids=[att]), att), att


def test_correction_evidence_serves_the_version_scanned_when_it_is_replaced_mid_read(client, isolated_app_database,
                                                                                     both_on, monkeypatch):
    """D2: the API's own read is pinned to the version the verdict was bound to."""
    from test_clinical_corrections import _as
    db = isolated_app_database
    store = _ReplacedMidRead()
    monkeypatch.setattr(storage, "_provider", store)
    path, att = _correction_evidence(client, db, monkeypatch)
    store.armed = True
    read = client.get(path, headers=_as("owner_o"))
    assert read.status_code == 200 and read.content == PDF, read.content       # the bytes scanned, not the new ones
    assert client.get(path, headers=_as("owner_o")).status_code == 404        # the next read finds the replacement
    assert _row(db, att)["scan_stale"]["reason"] == "object_changed"


def test_correction_evidence_whose_bytes_are_not_the_ones_scanned_is_refused(client, isolated_app_database, both_on,
                                                                             monkeypatch):
    """D2: with no versions the read can't be pinned, so the API hashes what it is about to serve. Bytes that aren't
    the ones scanned are never served, and the file goes stale."""
    from test_clinical_corrections import _as
    db = isolated_app_database
    store = _ReplacedMidRead(versioned=False)
    monkeypatch.setattr(storage, "_provider", store)
    path, att = _correction_evidence(client, db, monkeypatch)
    store.armed = True
    refused = client.get(path, headers=_as("owner_o"))
    assert refused.status_code == 404 and b"replaced" not in refused.content, refused.content
    row = _row(db, att)
    assert row["scan_state"] == "pending" and row["scan_stale"]["reason"] == "bytes_changed"
    assert row["scan_result"]["evidence"]["stale"] is True
    assert row["scan_result"]["evidence"]["retention_eligible"] is False
    assert db.audit_log.count_documents({"action": "clinical_correction_request.evidence.read"}) == 0


def _s3():
    return storage.S3CompatibleStorage(endpoint_url="https://store.example.test", region="auto",
                                       access_key="synthetic", secret_key="synthetic", bucket="synthetic-bucket",
                                       public_base_url="https://media.example.test")


def test_the_s3_store_reads_and_links_the_version_asked_for():
    """D2: GetObject and the signed link carry VersionId when one is asked for, and only then. Nothing leaves the
    process: botocore's Stubber answers, and a signed link is built locally."""
    import io
    from botocore.response import StreamingBody
    from botocore.stub import Stubber
    s3 = _s3()
    with Stubber(s3._client) as stub:
        for version in ("v7", None):
            asked = {"version_id": version} if version else {}
            stub.add_response("get_object", {"Body": StreamingBody(io.BytesIO(PDF), len(PDF))},
                              {"Bucket": "synthetic-bucket", "Key": "k", **({"VersionId": version} if version else {})})
            assert asyncio.run(s3.fetch("k", **asked)) == PDF
        stub.assert_no_pending_responses()
    assert "versionId=v7" in s3.prepare_read(key="k", ttl_minutes=1, version_id="v7")
    assert "versionId" not in s3.prepare_read(key="k", ttl_minutes=1)
    assert storage.LocalDevStorage().prepare_read(key="k", version_id="v7") == "/api/uploads/_stub_/k/read"


# ---------------- Review 5: a protected recovery file binds to its verified bytes ----------------

def test_a_participant_reply_file_binds_to_its_verified_bytes(client, isolated_app_database, both_on):
    """D8: a private file prepared from a reply draft has no store key. It is submitted from its own retained,
    hash-verified bytes, bound to them, and sent and opened under both switches."""
    from test_participant_inbox_reads import headers as inbox_headers, seed as inbox_seed
    from test_participant_replies import open_draft, payload, private_file, url
    db = inbox_seed(isolated_app_database)
    body = payload(client)
    identity, content = private_file(client, open_draft(client, body))
    body["attachment_ids"] = [identity]
    held = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert held.status_code == 422 and held.json()["detail"] == attachment_scan.NOT_CLEAN, held.text
    sub = _submit(db, identity)
    assert sub is not None and sub["data"] == content and sub["sha256"] == hashlib.sha256(content).hexdigest()
    assert _verdict(db, identity, submission_id=sub["submission_id"], scanned_sha256=sub["sha256"]) is True
    ev = _row(db, identity)["scan_result"]["evidence"]
    assert ev["bound"] is True and ev["identity_kind"] == "recovery" and ev["retention_eligible"] is True
    sent = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert sent.status_code == 201, sent.text
    download = f"/api/messages/{sent.json()['result']['id']}/attachments/{identity}/download"
    opened = client.get(download, headers=inbox_headers("trainer", "trainer"))
    assert opened.status_code == 200 and opened.content == content
    db.message_attachments.update_one({"id": identity}, {"$set": {"sha256": "0" * 64}})   # no longer what was bound
    assert client.get(download, headers=inbox_headers("trainer", "trainer")).status_code == 404
    assert _row(db, identity)["scan_stale"]["reason"] == "object_changed"


# ---------------- Review 5: limits of the surrogate identity and of a list, pinned ----------------

def test_without_versions_a_re_upload_within_the_same_second_is_not_told_apart(client, isolated_app_database, both_on,
                                                                              monkeypatch):
    """D10, a documented limit: a last-modified time has one-second resolution, so the same bytes uploaded again within
    the same second (same ETag, same size) can't be told apart from the upload scanned. Other bytes still change the
    ETag. Neither is ever retention-eligible."""
    db = isolated_app_database
    store = VersionedStore(versioned=False)
    monkeypatch.setattr(storage, "_provider", store)
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    store.put(key, PDF, same_second=True)                                     # a second upload of the same bytes
    assert len(store.objects[key]) == 2
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True    # not told apart
    ev = _row(db, att)["scan_result"]["evidence"]
    assert ev["identity_kind"] == "etag_modified_size" and ev["retention_eligible"] is False
    store.put(key, PDF[:-1] + b"?", same_second=True)                         # other bytes, same size, same second
    assert _send(client, att).status_code == 422                              # the ETag tells these apart
    assert _row(db, att)["scan_stale"]["reason"] == "object_changed"


def test_a_list_names_a_replaced_file_until_a_read_finds_the_change(client, isolated_app_database, both_on, store):
    """D3, documented: a list reads no store. The download refuses the replaced object; the list drops it from then."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    msg = _sent(client, att)
    store.put(key, b"%PDF-1.4 replaced\n")
    assert [a["id"] for a in _listed(client, GROOM, msg)] == [att]
    assert _download(client, GROOM, msg, att).status_code == 404
    assert _listed(client, GROOM, msg) == []


# ---------------- Review 5: paths no test reached (surviving mutants) ----------------

def test_a_submission_hashes_the_bytes_read_not_the_hash_the_upload_declared(client, isolated_app_database, both_on,
                                                                            store):
    """E9."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    declared = hashlib.sha256(b"what the uploader said it sent").hexdigest()
    db.message_attachments.update_one({"id": att}, {"$set": {"sha256": declared}})
    sub = _submit(db, att)
    assert sub["sha256"] == SHA != declared
    assert db.attachment_scan_submissions.find_one({"id": sub["submission_id"]})["sha256"] == SHA
    assert _verdict(db, att, submission_id=sub["submission_id"], scanned_sha256=declared) is False
    _refused(db, att, "hash_mismatch")


class _Shifting(VersionedStore):
    """A store whose answers don't hold while a submission reads it."""

    def __init__(self, change):
        super().__init__()
        self.change, self.stats = change, 0

    async def stat(self, key):
        self.stats += 1
        answer = await super().stat(key)
        if self.change == "after-stat" and self.stats == 2:
            return {**answer, "version_id": "v-later"}             # replaced while it was read
        if self.change == "length":
            return {**answer, "size": answer["size"] + 1}          # not the length read
        return answer


@pytest.mark.parametrize("change", ["after-stat", "length"])
def test_a_read_whose_object_does_not_hold_submits_nothing(client, isolated_app_database, both_on, monkeypatch,
                                                           change):
    """E7, E8: the identity after the read differs from before it, or the bytes read aren't the size the store names."""
    db = isolated_app_database
    store = _Shifting(change)
    monkeypatch.setattr(storage, "_provider", store)
    att, key = _ready(client, db, store)
    store.stats = 0
    assert _submit(db, att) is None
    assert db.attachment_scan_submissions.count_documents({}) == 0


@pytest.mark.parametrize("claim", ["not-a-hash", "g" * 64, SHA[:-1], 12345],
                         ids=["words", "non-hex-64", "63-hex", "a-number"])
def test_a_scanner_hash_that_is_not_a_sha256_binds_nothing(client, isolated_app_database, both_on, store, claim):
    """E16: with a valid submission, a reported hash that isn't one is a mismatch, never a pass."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"], scanned_sha256=claim) is False
    ev = _refused(db, att, "hash_mismatch")
    assert ev["claimed_sha256"] is None and ev["submission_id"] == sub["submission_id"]


def test_landed_verdicts_are_kept_and_only_the_last_twenty(client, isolated_app_database, both_on, store):
    """A15, A16."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    for n in range(22):
        assert _verdict(db, att, state="unavailable", at=f"2026-12-08T10:{n:02d}:00+00:00") is True
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"], at="2026-12-08T11:00:00+00:00") is True
    verdicts = _row(db, att)["scan_verdicts"]
    assert len(verdicts) == 20
    assert [v["at"] for v in verdicts[:-1]] == [f"2026-12-08T10:{n:02d}:00+00:00" for n in range(3, 22)]
    assert verdicts[-1]["state"] == "clean" and verdicts[-1]["evidence"]["bound"] is True
    assert verdicts[-1]["evidence"]["submission_id"] == sub["submission_id"]


@pytest.mark.parametrize("switches", [(RECHECK,), (attachment_scan.GATE,), ()], ids=["gate-off", "recheck-off", "off"])
def test_with_either_switch_off_a_read_does_not_recheck_and_changes_nothing(client, isolated_app_database, monkeypatch,
                                                                            store, switches):
    """E18."""
    db = isolated_app_database
    _switches(monkeypatch, RECHECK, attachment_scan.GATE)
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    store.put(key, b"%PDF-1.4 replaced\n")                                   # stale, with both on
    _switches(monkeypatch, *switches)
    before = _row(db, att)
    assert _run(db, lambda m: evidence.still_bound(m, before)) is True
    assert _row(db, att) == before


def test_a_read_the_store_cannot_check_is_a_503_and_changes_nothing(client, isolated_app_database, both_on, store,
                                                                    monkeypatch):
    """E20."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    msg = _sent(client, att)
    before = _row(db, att)

    async def outage(key):
        raise RuntimeError("synthetic store outage")
    monkeypatch.setattr(store, "stat", outage)
    assert _download(client, GROOM, msg, att).status_code == 503
    assert _row(db, att) == before


CANNOT_NAME = pytest.mark.parametrize("answer", [None, {"exists": True, "size": len(PDF)}],
                                      ids=["no-answer", "no-identity"])


@CANNOT_NAME
def test_a_read_the_store_cannot_name_the_object_for_is_a_503_and_changes_nothing(client, isolated_app_database,
                                                                                  both_on, store, monkeypatch, answer):
    """4972799261: a store that can't say what it holds (a stat answering None, as the local stub that a broken store
    configuration falls back to does, or an object it can't name) hasn't said the object changed. The read is a 503,
    and the verdict and its digest stay as they are."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    msg = _sent(client, att)
    before = _row(db, att)

    async def cannot_name(key):
        return answer
    monkeypatch.setattr(store, "stat", cannot_name)
    assert _download(client, GROOM, msg, att).status_code == 503
    assert _row(db, att) == before and before["scan_result"]["sha256"] == SHA


@CANNOT_NAME
def test_a_verdict_the_store_cannot_name_the_object_for_binds_nothing_as_unavailable(client, isolated_app_database,
                                                                                    both_on, store, monkeypatch,
                                                                                    answer):
    """4972799261: the bind records ``store_unavailable``, not ``object_changed``: nothing is known to have changed."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)

    async def cannot_name(key):
        return answer
    monkeypatch.setattr(store, "stat", cannot_name)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is False
    _refused(db, att, "store_unavailable")


def test_an_object_the_store_says_is_gone_goes_stale(client, isolated_app_database, both_on, store):
    """4972799261's other side: a store that says the object isn't there has answered. The file goes stale."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    msg = _sent(client, att)
    del store.objects[key]                                                    # stat: {"exists": False}
    assert _download(client, GROOM, msg, att).status_code == 404
    row = _row(db, att)
    assert row["scan_state"] == "pending" and row["scan_stale"]["reason"] == "object_changed"
    assert "sha256" not in row["scan_result"]


def test_correction_evidence_whose_object_was_replaced_is_refused(client, isolated_app_database, both_on, store,
                                                                  monkeypatch):
    """R2."""
    from test_clinical_corrections import _as
    db = isolated_app_database
    path, att = _correction_evidence(client, db, monkeypatch)
    assert client.get(path, headers=_as("owner_o")).status_code == 200
    store.put(_row(db, att)["storage_key"], b"%PDF-1.4 replaced\n")
    assert client.get(path, headers=_as("owner_o")).status_code == 404
    row = _row(db, att)
    assert row["scan_state"] == "pending" and row["scan_stale"]["reason"] == "object_changed"


def test_the_s3_store_names_an_objects_version_and_time():
    """R3, R4: head_object's VersionId and LastModified are what the identity is made of. Stubbed; nothing leaves."""
    from datetime import datetime, timezone
    from botocore.stub import Stubber
    s3 = _s3()
    when = datetime(2026, 12, 8, 10, 0, 1, tzinfo=timezone.utc)
    with Stubber(s3._client) as stub:
        stub.add_response("head_object", {"ContentLength": len(PDF), "ContentType": "application/pdf", "ETag": '"e1"',
                                          "VersionId": "v7", "LastModified": when},
                          {"Bucket": "synthetic-bucket", "Key": "k"})
        stub.add_client_error("head_object", service_error_code="404", http_status_code=404,
                              expected_params={"Bucket": "synthetic-bucket", "Key": "gone"})
        assert asyncio.run(s3.stat("k")) == {"exists": True, "size": len(PDF), "content_type": "application/pdf",
                                             "etag": '"e1"', "version_id": "v7",
                                             "last_modified": "2026-12-08T10:00:01+00:00"}
        assert asyncio.run(s3.stat("gone")) == {"exists": False}
        stub.assert_no_pending_responses()


# ---------------- Faults that survived review 6 (8 Dec), closed when this thread took B34 back (17 Dec) ----------------

class _FloatSizeStore(VersionedStore):
    """A store that names an object's size as a float (as a JSON reader can), not a whole number of bytes."""

    async def stat(self, key):
        found = await super().stat(key)
        if found.get("exists"):
            found["size"] = float(found["size"])
        return found


def test_a_store_that_names_no_whole_byte_size_submits_nothing(client, isolated_app_database, both_on, monkeypatch):
    db = isolated_app_database
    store = _FloatSizeStore()
    monkeypatch.setattr(storage, "_provider", store)
    att, _key = _ready(client, db, store)
    assert _submit(db, att) is None
    assert db.attachment_scan_submissions.count_documents({"attachment_id": att}) == 0


def test_a_reply_file_whose_bytes_arent_its_recorded_size_submits_nothing(isolated_app_database, both_on, monkeypatch):
    from core import recovery_attachments
    db = isolated_app_database
    data = b"%PDF-1.4 a reply's file\n"
    db.message_attachments.insert_one({"id": "att-reply", "status": "uploaded", "storage_provider": evidence.RECOVERY_PROVIDER,
                                       "private_draft_id": "pd-1", "private_attachment_id": "pa-1"})
    recorded = {"size": len(data) + 1}

    async def raw_file(_db, draft, item):
        assert (draft, item) == ("pd-1", "pa-1")
        return dict(recorded), data
    monkeypatch.setattr(recovery_attachments, "raw_file", raw_file)
    assert _submit(db, "att-reply") is None
    recorded["size"] = len(data)
    assert _submit(db, "att-reply")["sha256"] == hashlib.sha256(data).hexdigest()   # the size agrees: submitted


def test_a_read_never_reopens_a_file_an_infected_verdict_closed_while_it_checked(client, isolated_app_database,
                                                                                both_on, store):
    """A read finds the object replaced, but an infected verdict on the same submission landed while it looked: the
    file stays closed as infected, never pending again."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True
    row = _row(db, att)

    async def go(m):
        real = store.stat

        async def stat(k):
            store.stat = real
            await attachment_scan.record_result(m, att, state="infected", scanner="test-stub",
                                                submission_id=sub["submission_id"])
            store.put(key, b"%PDF-1.4 replaced\n")
            return await real(k)
        store.stat = stat
        return await evidence.still_bound(m, row)
    assert _run(db, go) is False
    after = _row(db, att)
    assert after["scan_state"] == "infected" and "scan_stale" not in after, after


class _Watched:
    """The database as record_result sees it, each ``message_attachments.update_many`` reported to ``seen`` (its filter,
    its update and its result) as it returns."""

    def __init__(self, db, seen):
        self._db, self._seen = db, seen

    def __getattr__(self, name):
        return getattr(self._db, name)

    def __getitem__(self, name):
        return self._db[name]

    @property
    def message_attachments(self):
        return _WatchedFiles(self._db.message_attachments, self._seen)


class _WatchedFiles:
    def __init__(self, files, seen):
        self._files, self._seen = files, seen

    def __getattr__(self, name):
        return getattr(self._files, name)

    async def update_many(self, where, update, **kwargs):
        done = await self._files.update_many(where, update, **kwargs)
        await self._seen(where, update, done)
        return done


def test_an_infected_verdict_closes_a_file_a_read_demotes_while_it_is_written(client, isolated_app_database, both_on,
                                                                              store):
    """arch-4: a read finds the object replaced and demotes the clean file to pending while an infected answer is being
    written. The file ends infected (withheld), never pending, where a later clean answer could reopen it."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    assert _verdict(db, att, submission_id=_submit(db, att)["submission_id"]) is True
    judged = _row(db, att)
    demoted = []

    async def go(m):
        async def seen(where, update, done):
            # once, just after the first write that could take a pending copy has returned
            if not demoted and "pending" in str(where) and "scan_state" in update.get("$set", {}):
                demoted.append(where)
                await evidence._mark_stale(m, judged, judged["scan_result"]["evidence"], "object_changed")
        return await attachment_scan.record_result(_Watched(m, seen), att, state="infected", scanner="test-stub")
    answered = _run(db, go)
    assert demoted
    row = _row(db, att)
    assert row["scan_state"] == "infected" and attachment_scan.withheld(row), row
    assert answered is True


@pytest.mark.parametrize("state", ["infected", "unavailable"])
def test_an_answer_writes_its_evidence_and_digest_only_to_the_copy_it_scanned(client, isolated_app_database, both_on,
                                                                              store, state):
    """4972799279: an infected or unavailable answer reaches every copy of the file, but the evidence of the bytes
    scanned, and the day-90 digest, belong only to the copy on the object submitted. An unavailable answer vouches for
    no bytes, so it writes no digest at all."""
    db = isolated_app_database
    att, k1 = _ready(client, db, store)
    k2 = k1 + "-copy"
    db.message_attachments.insert_one({**_row(db, att), "storage_key": k2})
    sub = _run(db, lambda m: evidence.submit(m, att, storage_key=k1))
    assert _verdict(db, att, state=state, submission_id=sub["submission_id"]) is True
    rows = {r["storage_key"]: r for r in db.message_attachments.find({"id": att}, {"_id": 0})}
    assert {k: r["scan_state"] for k, r in rows.items()} == {k1: state, k2: state}    # every copy takes the answer
    other = rows[k2]["scan_result"]
    assert "sha256" not in other                                                    # no digest of k1's bytes on k2
    assert other["evidence"]["bound"] is False and other["evidence"]["reason"] == "other_copy"
    assert other["evidence"]["storage_key"] is None and other["evidence"]["submission_id"] is None
    mine = rows[k1]["scan_result"]
    assert mine["evidence"]["bound"] is True and mine["evidence"]["storage_key"] == k1
    assert mine.get("sha256") == (SHA if state == "infected" else None)


def test_a_delayed_clean_verdict_never_replaces_one_on_a_newer_object(client, isolated_app_database, both_on, store,
                                                                      monkeypatch):
    """4972799270: the answer on the first object is bound (its object is still current), and then, before it is
    written, the object is replaced, submitted and found clean. The delayed answer must not replace the newer one: it
    is bound again, finds its object gone, and moves nothing."""
    db = isolated_app_database
    att, key = _ready(client, db, store)
    first = _submit(db, att)
    real, newer = evidence.bind, []

    async def bind(m, attachment_id, **kwargs):
        found = await real(m, attachment_id, **kwargs)
        if not newer:   # once: everything a newer object's answer does, after the first answer's bind
            newer.append(None)
            store.put(key, b"%PDF-1.4 replaced\n")
            second = await evidence.submit(m, att)
            newer.append(second["submission_id"])
            assert await attachment_scan.record_result(m, att, state="clean", scanner="test-stub",
                                                       submission_id=second["submission_id"])
        return found
    monkeypatch.setattr(evidence, "bind", bind)
    answered = _verdict(db, att, submission_id=first["submission_id"])
    row = _row(db, att)
    assert row["scan_state"] == "clean" and row["scan_result"]["evidence"]["submission_id"] == newer[1], row
    assert _run(db, lambda m: evidence.still_bound(m, row)) is True                # the newer verdict holds
    assert answered is False
    last = row["scan_verdicts"][-1]
    assert (last["evidence"]["submission_id"], last["evidence"]["reason"]) == (first["submission_id"], "object_changed")


def test_an_unavailable_answer_for_a_file_with_no_state_is_written_once(isolated_app_database, monkeypatch):
    """minor-1: one write gives a copy with no state its answer. The legacy move used to come first, and the next move
    (pending or unavailable) then matched the copy it had just answered: a second write for one answer."""
    _switches(monkeypatch)
    db = isolated_app_database
    db.message_attachments.insert_one({"id": "f-legacy", "status": "uploaded"})
    matched = []

    async def go(m):
        async def seen(where, update, done):
            matched.append(done.matched_count)
        return await attachment_scan.record_result(_Watched(m, seen), "f-legacy", state="unavailable",
                                                   scanner="test-stub")
    assert _run(db, go) is True
    assert sum(matched) == 1, matched
    row = _row(db, "f-legacy")
    assert row["scan_state"] == "unavailable" and row["scan_legacy"] is True


def test_a_read_is_pinned_only_to_a_version_of_its_own_copy_with_both_switches_on(monkeypatch):
    ev = {"bound": True, "identity_kind": "version", "storage_key": "k-1", "storage_version": "v1"}
    row = {"scan_state": "clean", "storage_key": "k-1", "scan_result": {"state": "clean", "evidence": ev}}
    _switches(monkeypatch, RECHECK, attachment_scan.GATE)
    assert evidence.pinned(row) == {"version_id": "v1"}
    assert evidence.pinned({**row, "storage_key": "k-2"}) == {}   # a copy on another key names no version of its own
    _switches(monkeypatch, RECHECK)                                # the recheck without the gate: nothing is pinned
    assert evidence.pinned(row) == {}


def test_bytes_served_for_a_clean_file_bound_to_nothing_are_refused(isolated_app_database, both_on):
    db = isolated_app_database
    row = {"id": "att-x", "scan_state": "clean", "scan_result": {"state": "clean", "evidence": {"bound": False}}}
    assert _run(db, lambda m: evidence.served_bytes_hold(m, row, PDF)) is False


def test_a_reply_files_verdict_moves_only_the_copies_of_its_own_draft_file():
    ev = {"identity_kind": "recovery", "private_draft_id": "pd-1", "private_attachment_id": "pa-1"}
    assert evidence.copies(ev) == {"storage_provider": evidence.RECOVERY_PROVIDER, "private_draft_id": "pd-1",
                                   "private_attachment_id": "pa-1"}


def test_a_send_of_a_file_a_correction_request_holds_is_refused_as_not_claimable_and_checks_no_object(
        client, isolated_app_database, both_on, store):
    """The send can't take a held file whatever its scan says, so it neither checks the object nor marks the file
    stale: it gives the existing refusal."""
    from core.provider_messaging import ATTACHMENT_NOT_CLAIMABLE
    db = isolated_app_database
    att, key = _ready(client, db, store)
    sub = _submit(db, att)
    assert _verdict(db, att, submission_id=sub["submission_id"]) is True
    db.message_attachments.update_one({"id": att}, {"$set": {"correction_request_id": "synthetic-request"}})
    store.put(key, b"%PDF-1.4 replaced\n")
    refused = _send(client, att)
    assert refused.status_code == 422 and refused.json()["detail"] == ATTACHMENT_NOT_CLAIMABLE, refused.text
    assert _row(db, att)["scan_state"] == "clean" and "scan_stale" not in _row(db, att)


def test_a_reply_files_bytes_are_served_only_while_they_are_the_ones_scanned(client, isolated_app_database, both_on,
                                                                           monkeypatch):
    from core import recovery_attachments
    from test_participant_inbox_reads import headers as inbox_headers, seed as inbox_seed
    from test_participant_replies import open_draft, payload, private_file, url
    db = inbox_seed(isolated_app_database)
    body = payload(client)
    identity, content = private_file(client, open_draft(client, body))
    body["attachment_ids"] = [identity]
    sub = _submit(db, identity)
    assert _verdict(db, identity, submission_id=sub["submission_id"], scanned_sha256=sub["sha256"]) is True
    sent = client.post(url() + "/replies", headers=inbox_headers(), json=body)
    assert sent.status_code == 201, sent.text
    download = f"/api/messages/{sent.json()['result']['id']}/attachments/{identity}/download"
    assert client.get(download, headers=inbox_headers("trainer", "trainer")).content == content
    real = recovery_attachments.raw_file

    async def other_bytes(m, draft, item):
        metadata, _content = await real(m, draft, item)
        return metadata, b"%PDF-1.4 not the bytes scanned\n"
    monkeypatch.setattr(recovery_attachments, "raw_file", other_bytes)
    assert client.get(download, headers=inbox_headers("trainer", "trainer")).status_code == 404
    assert _row(db, identity)["scan_stale"]["reason"] == "bytes_changed"
