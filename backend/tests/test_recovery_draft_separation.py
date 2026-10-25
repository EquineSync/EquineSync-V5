"""FF-39-R013: drafts are separate by author, barn, subject and record.

The same author editing two horses gets two drafts; saving one never fills
the other; reopening returns the same draft. (Separate check types of one
horse are covered by test_input_recovery's daily-check test.)
Another author in the same barn, or the same author in another barn, sees
none of them. In-process with the recovery router's fake store.
"""
from __future__ import annotations

from test_input_recovery import client, config, encrypted, open_draft, put  # noqa: F401 (autouse fixture)

GROOM = {"id": "groom", "barn_id": "barn", "role": "groom", "experience_level": "advanced"}


def _world():
    c, db, user = client(user=GROOM)
    for horse in ("horse-a", "horse-b"):
        db.horses.rows.append({"id": horse, "barn_id": "barn"})
    return c, db, user


def test_same_author_gets_one_draft_per_subject_and_saving_one_never_fills_another():
    c, db, _ = _world()
    a = open_draft(c, "care_daily_check", subject_id="horse-a", source_version="check_type:feed")
    b = open_draft(c, "care_daily_check", subject_id="horse-b", source_version="check_type:feed")
    assert a["draft_id"] != b["draft_id"] and a["binding"] != b["binding"]
    assert put(c, a, encrypted(a, {"check_type": "feed", "notes": "horse a only"})).status_code == 200
    again_b = open_draft(c, "care_daily_check", subject_id="horse-b", source_version="check_type:feed")
    assert again_b["draft_id"] == b["draft_id"] and again_b.get("snapshot") is None
    again_a = open_draft(c, "care_daily_check", subject_id="horse-a", source_version="check_type:feed")
    assert again_a["draft_id"] == a["draft_id"] and again_a["snapshot"] is not None
    # A ciphertext made for one subject's binding cannot be written to another.
    assert put(c, b, encrypted(b, {"check_type": "feed"}, binding=a["binding"])).status_code == 422


def test_another_author_or_barn_never_opens_or_reads_the_first_authors_draft():
    c, db, _ = _world()
    mine = open_draft(c, "care_daily_check", subject_id="horse-a", source_version="check_type:feed")
    assert put(c, mine, encrypted(mine, {"check_type": "feed", "notes": "mine"})).status_code == 200
    other, _, _ = client(db=db, user={**GROOM, "id": "groom-2"})
    theirs = open_draft(other, "care_daily_check", subject_id="horse-a", source_version="check_type:feed")
    assert theirs["draft_id"] != mine["draft_id"] and theirs.get("snapshot") is None
    assert c.get(f'/api/recovery-drafts/{mine["draft_id"]}').status_code == 200      # the owner still reads it
    for outsider in (other, client(db=db, user={**GROOM, "barn_id": "barn-2"})[0]):
        refused = outsider.get(f'/api/recovery-drafts/{mine["draft_id"]}')
        assert refused.status_code == 404 and refused.json()["detail"]["code"] == "recovery_not_found", refused.text
