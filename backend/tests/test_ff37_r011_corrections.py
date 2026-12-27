"""FF-37-R011 (AC011): an authorized source correction changes the next report, never one already released.

"Correct ride 45→40 after exporting report V1, then rerun V2. Then V1 still records original as-of 45; V2 shows 40 with
linked correction provenance. Unknown evidence stays unknown, not an arbitrary percent-confidence claim."

Proved on an expense correction (FF-36-R005), the one report source that keeps its original (Q3 (a), #1701
8126432789). Ride entries keep no correction history; ride lineage is deferred to G9
(docs/G9_DEFERRED_CATALOG_ROWS.md:56-58). With ``report_release_integrity`` on, each release's audit entry carries the
sha256 of the bytes sent and a rows digest (routes/report_exports.py). Real app and MongoDB, as in
test_expense_corrections.py. Tests only.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from test_expense_corrections import _create, _export_row, _patch, _sheet_rows, barn, on  # noqa: F401  (fixtures)

FAMILY = "/api/reports/families/finance/export"


@pytest.fixture
def integrity(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_release_integrity")


def releases(db):
    """Every release audit entry, oldest first, as stored."""
    return list(db.audit_log.find({"action": "report_export.generated"}, {"_id": 0}).sort("ts", 1))


def export(client, who, fmt):
    response = client.post(FAMILY, headers=who, json={"format": fmt})
    assert response.status_code == 200, response.text
    return response


def test_a_correction_changes_the_next_export_and_leaves_the_released_one_as_it_was(client, barn, on, integrity):
    db, people = barn
    made = _create(client, people["owner"], vendor="Feed store", amount=45)
    # Another expense already corrected, so V1 carries the correction columns and V2 differs from it only in cells.
    earlier = _create(client, people["owner"], vendor="Tack shop", amount=12)
    assert _patch(client, people["manager"], earlier["id"], {"amount": 10}, "Refund").status_code == 200

    v1 = export(client, people["manager"], "manifest")
    v1_row = _export_row(v1, FAMILY, made["id"])
    assert v1_row["amount"] == 45 and not v1_row.get("original") and not v1_row.get("correction_count")
    [v1_audit] = releases(db)
    assert v1_audit["metadata"]["released_sha256"] == "sha256:" + hashlib.sha256(v1.content).hexdigest()
    assert v1.json()["context"]["rows_digest"] == v1_audit["metadata"]["rows_digest"]

    corrected = _patch(client, people["manager"], made["id"], {"amount": 40}, "Receipt said 40")
    assert corrected.status_code == 200, corrected.text

    v2 = export(client, people["manager"], "manifest")
    v2_row = _export_row(v2, FAMILY, made["id"])
    # V2 shows the corrected value with its provenance: the original it came from, how many corrections, its review.
    assert v2_row["amount"] == 40
    assert json.loads(v2_row.get("original") or "null") == {"amount": 45, "currency": None, "basis": "as_entered"}
    assert (v2_row.get("correction_count"), v2_row.get("review_status")) == (1, "unreviewed")
    # V1's record is exactly as released: its entry is unchanged, it still fingerprints V1's bytes and rows, and
    # V2 is a new release with its own.
    first, second = releases(db)
    assert first == v1_audit
    assert second["metadata"]["rows_digest"] != v1_audit["metadata"]["rows_digest"]
    assert second["metadata"]["released_sha256"] == "sha256:" + hashlib.sha256(v2.content).hexdigest()
    assert v2.json()["context"]["rows_digest"] == second["metadata"]["rows_digest"]


def test_a_corrected_value_carries_its_original_in_every_format_and_no_confidence_figure(client, barn, on, integrity):
    db, people = barn
    made = _create(client, people["owner"], vendor="Feed store", amount=45)
    assert _patch(client, people["manager"], made["id"], {"amount": 40}, "Receipt said 40").status_code == 200
    manifest = export(client, people["manager"], "manifest")
    workbook = export(client, people["manager"], "xlsx")
    [row] = [r for r in _sheet_rows(workbook.content, "Expenses") if r.get("id") == made["id"]]
    assert row["amount"] == 40 and json.loads(row.get("original") or "{}").get("amount") == 45
    assert row.get("correction_count") == 1
    # Unknown stays unknown: no confidence column or figure is released anywhere.
    for response in (manifest, workbook):
        assert "confidence" not in response.content.decode("latin-1").lower()
    # Both releases describe the same rows, whatever the format.
    digests = {r["metadata"]["rows_digest"] for r in releases(db)}
    assert len(digests) == 1
