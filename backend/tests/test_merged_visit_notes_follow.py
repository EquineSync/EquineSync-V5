"""Founder C93 and the lead (11 Nov 2026): a provider's visit note stays on a profile merged away (#1371), and the three
readers that showed it once it moved to the kept horse still show it, read through that horse. Visibility equals what it
was when notes moved. A merge run moved a profile's rows in its own barn only (the kept horse's barn at the time), there
was no run while the move switch was off, and along a chain a row moved on only within the same barn. So a reader shows
a note from a merged-away profile exactly where its merge run would have moved it, then filters it as it filters the
kept horse's own. An unrelated horse's notes, merged or not, never appear.

The readers: the ledger share (core/horse_ledger_grants.compose_granted_view), the provider handover's predecessor
records (core/provider_succession.predecessor_records), the provider's operating center
(routes/service_provider_center) and the provider's visit-notes export (core/provider_reports), the last two through
provider_access.grant_note_filter. Real app and Mongo."""
from __future__ import annotations

import pytest

import test_provider_succession as su
import test_provider_visits_screen_contract as pvs
from test_granted_view_account_ids import _view

FAR = "mvn-far-barn"
SHOWN = {"n-kept", "n-dup", "n-chain"}


def _layout(db, *, barn: str, kept: str, provider: str, prefix: str):
    """Profiles merged into the kept horse by merge runs in its barn (one by a chain), and the cases that never moved a
    note: a chain whose first merge ran in another barn, a merge made with the move switch off (no run), a stale pointer
    with no merge at all, and an unrelated horse with its own merged-away profile. A note on each, by one provider."""
    def horse(name, into=None, horse_barn=barn):
        return {"id": f"{prefix}-{name}", "barn_id": horse_barn, "name": name.title(),
                **({"lifecycle_state": "merged", "merged_into_horse_id": into} if into else {})}

    def run(source, target, run_barn=barn):
        return {"id": f"run-{source}", "merge_id": f"run-{source}", "source_horse_id": source, "target_horse_id": target,
                "barn_id": run_barn, "state": "completed", "created_at": "2026-10-01T00:00:00+00:00"}
    dup, dup2, dup3 = f"{prefix}-dup", f"{prefix}-dup2", f"{prefix}-dup3"
    stranger = f"{prefix}-stranger"
    db.horses.insert_many([horse("dup", kept), horse("dup2", dup), horse("dup3", dup, FAR), horse("off", kept),
                           horse("pointer", kept, FAR), horse("stranger"), horse("stranger-dup", stranger)])
    db.horse_merge_runs.insert_many([run(dup, kept), run(dup2, dup), run(dup3, dup, FAR),
                                     run(f"{prefix}-stranger-dup", stranger)])
    db.horse_merges.insert_one({"id": "m-off", "barn_id": barn, "source_horse_id": f"{prefix}-off", "target_horse_id": kept,
                                "status": "applied"})   # merged while the move switch was off: no run moved anything

    def note(nid, horse_id, note_barn=barn, created="2026-11-01"):
        return {"id": nid, "provider_user_id": provider, "provider_name": "Vet", "horse_id": horse_id,
                "barn_id": note_barn, "category": "exam", "title": nid, "visit_date": created,
                "created_at": f"{created}T00:00:00+00:00"}
    db.provider_visit_notes.insert_many([
        note("n-kept", kept),
        note("n-dup", dup, created="2026-11-02"),
        note("n-chain", dup2, created="2026-11-03"),
        note("n-dup-far", dup, FAR),                    # a merge run never moved a row from another barn
        note("n-chain-far", dup3, FAR),                 # moved onto dup in FAR, but dup's merge ran in this barn
        note("n-off", f"{prefix}-off"),
        note("n-pointer", f"{prefix}-pointer", FAR),
        note("n-stranger", stranger),
        note("n-stranger-dup", f"{prefix}-stranger-dup")])


def _far_note(db, kept):
    # The horse's own, read as before; the vet's own note, since another provider's shows only under an owner-issued
    # share (the lead, 15 Nov 2026) and this test is about the barn a grant names.
    db.provider_visit_notes.insert_one({"id": "n-kept-far", "provider_user_id": pvs.VET, "horse_id": kept, "barn_id": FAR,
                                        "title": "x", "created_at": "2026-10-01T00:00:00+00:00"})


def test_the_share_reads_notes_left_on_a_merged_profile_where_they_moved(isolated_app_database):
    db = isolated_app_database
    pvs.seed(db)
    _layout(db, barn=pvs.BARN, kept="pvs-h1", provider=pvs.VET, prefix="pvs")
    _far_note(db, "pvs-h1")
    notes = _view(db)["provider_visit_notes"]
    assert [n["id"] for n in notes] == ["n-chain", "n-dup", "n-kept", "n-kept-far"]   # one list, newest first


def test_the_share_still_reads_them_after_the_kept_horse_moves_barns(isolated_app_database):
    """Moved notes kept their barn when the horse later moved, and the share reads a horse's notes in any barn."""
    db = isolated_app_database
    pvs.seed(db)
    _layout(db, barn=pvs.BARN, kept="pvs-h1", provider=pvs.VET, prefix="pvs")
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "mvn-new-barn"}})
    assert {n["id"] for n in _view(db)["provider_visit_notes"]} == SHOWN


def test_a_note_written_after_its_merge_finished_never_shows(isolated_app_database):
    """A run moved the rows written before it finished (the sweep advances running runs only), so a note a provider
    writes on the merged-away profile afterwards stayed there, as it does now. In the order the merge route allows (a
    merged-away profile is never a merge target, so the deeper merge finishes first): dup2 into dup finished on 2 Nov,
    then dup into the kept horse on 6 Nov. A note on dup2 from before 2 Nov moved twice; one from 3 Nov stayed on dup2;
    one on dup from 7 Nov stayed on dup."""
    db = isolated_app_database
    pvs.seed(db)
    _layout(db, barn=pvs.BARN, kept="pvs-h1", provider=pvs.VET, prefix="pvs")
    db.horse_merge_runs.update_one({"source_horse_id": "pvs-dup2"}, {"$set": {"finished_at": "2026-11-02T12:00:00+00:00"}})
    db.horse_merge_runs.update_one({"source_horse_id": "pvs-dup"}, {"$set": {"finished_at": "2026-11-06T00:00:00+00:00"}})

    def note(nid, horse_id, created):
        return {"id": nid, "provider_user_id": pvs.VET, "horse_id": horse_id, "barn_id": pvs.BARN, "title": nid,
                "created_at": created}
    db.provider_visit_notes.insert_many([note("n-chain-early", "pvs-dup2", "2026-11-02T06:00:00+00:00"),
                                         note("n-late", "pvs-dup", "2026-11-07T00:00:00+00:00")])
    # n-chain (dup2, 3 Nov) was written after dup2's merge finished; n-dup (dup, 2 Nov) before dup's.
    assert {n["id"] for n in _view(db)["provider_visit_notes"]} == {"n-kept", "n-dup", "n-chain-early"}


def test_a_run_with_no_barn_reaches_the_notes_with_no_barn(isolated_app_database):
    """A merge run moved rows in its barn as stored, and _one_pass queried barn_id: None for a run with none, which
    matches the rows with no barn and only those."""
    db = isolated_app_database
    pvs.seed(db)
    db.horses.insert_one({"id": "pvs-loose", "name": "Loose", "lifecycle_state": "merged", "merged_into_horse_id": "pvs-h1"})
    db.horse_merge_runs.insert_one({"id": "run-loose", "merge_id": "run-loose", "source_horse_id": "pvs-loose",
                                    "target_horse_id": "pvs-h1", "barn_id": None, "state": "completed"})
    db.provider_visit_notes.insert_many([
        {"id": "n-loose", "horse_id": "pvs-loose", "title": "x", "created_at": "2026-11-01T00:00:00+00:00"},
        {"id": "n-loose-barn", "horse_id": "pvs-loose", "barn_id": pvs.BARN, "title": "x",
         "created_at": "2026-11-02T00:00:00+00:00"}])
    assert {n["id"] for n in _view(db)["provider_visit_notes"]} == {"n-loose"}


def test_without_a_merge_the_share_reads_the_horse_alone(isolated_app_database):
    db = isolated_app_database
    pvs.seed(db)
    _layout(db, barn=pvs.BARN, kept="pvs-h1", provider=pvs.VET, prefix="pvs")
    db.horse_merge_runs.delete_many({"target_horse_id": "pvs-h1"})
    _far_note(db, "pvs-h1")
    assert {n["id"] for n in _view(db)["provider_visit_notes"]} == {"n-kept", "n-kept-far"}   # unchanged


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession")


def test_the_handover_reads_the_predecessors_notes_left_on_a_merged_profile(client, isolated_app_database, enabled):
    db = su.seed(isolated_app_database)
    su._accepted(client, db)
    _layout(db, barn=su.BARN, kept="su-h1", provider=su.VET, prefix="su")
    db.provider_visit_notes.insert_one({"id": "n-dup-other-vet", "provider_user_id": "su-other-vet", "horse_id": "su-dup",
                                        "barn_id": su.BARN, "title": "x", "created_at": "2026-11-04T00:00:00+00:00"})
    got = client.get(su.READ.format("su-h1"), headers=su.h(su.NEXT))
    assert got.status_code == 200, got.text
    [one] = got.json()["handovers"]
    # The predecessor's own, in this barn: on the kept horse (n-mine and n-kept) and left on its merged-away profiles.
    assert {n["id"] for n in one["visit_notes"]} == {"n-mine"} | SHOWN


@pytest.mark.parametrize("grant_barn", [True, False], ids=["grant_names_its_barn", "grant_names_no_barn"])
def test_the_operating_center_reads_notes_left_on_a_merged_profile(client, isolated_app_database, grant_barn):
    db = isolated_app_database
    pvs.seed(db)
    _layout(db, barn=pvs.BARN, kept="pvs-h1", provider=pvs.VET, prefix="pvs")
    _far_note(db, "pvs-h1")
    if not grant_barn:
        db.horse_provider_assignments.update_one({"id": "pvs-hpa-pvs-h1"}, {"$unset": {"barn_id": ""}})
    center = client.get("/api/service-provider/operating-center", headers=pvs.h(pvs.VET))
    assert center.status_code == 200, center.text
    # The kept horse's own notes read as before: a grant naming its barn reads that barn, one naming none reads any.
    # A merged-away profile's notes only where its merge run would have moved them.
    assert {n["id"] for n in center.json()["visit_notes"]} == SHOWN | (set() if grant_barn else {"n-kept-far"})


def test_the_visit_notes_export_reads_what_the_operating_center_reads(client, isolated_app_database):
    """The provider's own export (core/provider_reports, visits) used the operating center's filter, so it read moved
    notes too: it reads them the same way now, under the grant's barn, only the provider's own."""
    db = isolated_app_database
    pvs.seed(db)
    _layout(db, barn=pvs.BARN, kept="pvs-h1", provider=pvs.VET, prefix="pvs")
    db.provider_visit_notes.insert_one({"id": "n-dup-other-vet", "provider_user_id": "pvs-other", "horse_id": "pvs-dup",
                                        "barn_id": pvs.BARN, "title": "x", "visit_date": "2026-11-04",
                                        "created_at": "2026-11-04T00:00:00+00:00"})
    export = client.post("/api/service-provider/reports/visits/export", headers=pvs.h(pvs.VET), json={"format": "manifest"})
    assert export.status_code == 200, export.text
    assert {r["id"] for r in export.json()["sections"][0]["rows"]} == SHOWN
