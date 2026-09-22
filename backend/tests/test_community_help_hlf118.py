"""G1 WS-E (HLF-118): independent review, recusal and appeal on community-help
reports, on the community-help router harness."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_community_help import MANAGER, RIDER, TRAINER, TRAINER_2, _client, _enable_facility, _notified, _opt_in, _report, _seeded_db  # noqa: E402


def test_recusal_and_a_single_appeal_to_a_different_reviewer(monkeypatch):
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed", notes="Fed 2 flakes").json()["report"]
    rid = report["id"]

    # the queue says who may decide; a recusal needs a reason and bars that reviewer
    assert _client(TRAINER, db).get("/api/community-help/review-queue").json()["reports"][0]["can_review"] is True
    assert _client(TRAINER, db).post(f"/api/community-help/reports/{rid}/recuse", json={}).status_code == 422
    assert _client(TRAINER, db).post(f"/api/community-help/reports/{rid}/recuse", json={"note": "I was the one who asked her to feed"}).status_code == 200
    assert _client(TRAINER, db).get("/api/community-help/review-queue").json()["reports"][0]["can_review"] is False
    assert _client(TRAINER, db).post(f"/api/community-help/reports/{rid}/approve", json={}).status_code == 409
    assert _client(TRAINER, db).post(f"/api/community-help/reports/{rid}/reject", json={"note": "no"}).status_code == 409

    # another reviewer rejects; only the reporter may appeal, once
    rejected = _client(TRAINER_2, db).post(f"/api/community-help/reports/{rid}/reject", json={"note": "Hay net was still full"})
    assert rejected.status_code == 200 and rejected.json()["report"]["status"] == "rejected"
    assert _client(TRAINER, db).post(f"/api/community-help/reports/{rid}/appeal", json={"note": "x"}).status_code == 403
    assert _client(RIDER, db).post(f"/api/community-help/reports/{rid}/appeal", json={}).status_code == 422
    appealed = _client(RIDER, db).post(f"/api/community-help/reports/{rid}/appeal", json={"note": "The net was the spare; I fed from the bin"})
    assert appealed.status_code == 200, appealed.text
    body = appealed.json()["report"]
    assert body["status"] == "pending_community_review" and body["appeal"]["previous_reviewer_user_id"] == "trainer-2" and "trainer-2" in body["recused_reviewer_ids"]
    assert [n["event_type"] for n in _notified(db, "manager-1")][-1] == "community_help.report_appealed"
    assert not [n for n in _notified(db, "trainer-2") if n["event_type"] == "community_help.report_appealed"]

    # the first reviewer cannot decide the appeal; the manager can; a second appeal is refused
    assert _client(TRAINER_2, db).post(f"/api/community-help/reports/{rid}/approve", json={}).status_code == 409
    queue = _client(MANAGER, db).get("/api/community-help/review-queue").json()
    assert queue["reports"][0]["can_review"] is True and queue["reports"][0]["appeal"]["reason"].startswith("The net")
    final = _client(MANAGER, db).post(f"/api/community-help/reports/{rid}/approve", json={"note": "Bin was used; accepted"})
    assert final.status_code == 200 and final.json()["report"]["status"] == "approved"
    assert _client(RIDER, db).post(f"/api/community-help/reports/{rid}/appeal", json={"note": "again"}).status_code == 409
