"""FU-HLC-01 slice 1: a horse's profile photo, kept by EquineSync, behind ``HLC_FEATURES=horse_profile_photo``.

The horse is the first record type of core/media_attachments.py. Its rule is the profile's own: whoever may edit the
horse's profile (PATCH /horses/{id}, ``horse_profile_writes.editable_horse``) may add, replace or remove its photo, and
no one else. The uploader agrees that no person can be recognised in the photo (``NO_PERSON``).

The browser prepares two JPEG copies from the chosen picture, drawn afresh so they carry no camera data: the display
copy at most ``DISPLAY_DRAW_EDGE`` pixels on its long edge and the thumbnail at most ``THUMB_DRAW_EDGE``
(frontend/src/lib/photoLimits.js says the same). The server accepts each up to its rendition's long edge and bytes.

The reads (routes/horses.py): the list gives each horse's thumbnail link as ``photo_url``, and a single horse its
display link with a ``photo`` block saying where the photo comes from and whether the reader may change it. A typed
address (the older ``photo_url`` field) shows until a photo is confirmed, which clears it; removing clears it too.
The block is part of the record, so a fellow barn member's shared view leaves it out and keeps ``photo_url``, as
before. With the switch off both reads return the stored rows unchanged and the routes answer 404, whatever rows exist.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

from core import hlc_features, horse_profile_writes
from core import media_attachments as ma

KB, MB = 1024, 1024 * 1024
DISPLAY = ma.Rendition("display", frozenset({"image/jpeg"}), 2 * MB, 2048)
THUMB = ma.Rendition("thumb", frozenset({"image/jpeg"}), 400 * KB, 800)
DISPLAY_DRAW_EDGE = 1600
THUMB_DRAW_EDGE = 640
NO_PERSON = ma.Statement("no_person_v1", "No person can be recognised in this photo.")


def enabled() -> bool:
    return hlc_features.enabled(hlc_features.HORSE_PROFILE_PHOTO)


async def _editable(db, user: Dict[str, Any], horse_id: str) -> ma.Subject:
    horse = await horse_profile_writes.editable_horse(db, user, horse_id)
    return ma.Subject(subject_id=horse["id"], barn_id=horse.get("barn_id"), horse_id=horse["id"])


async def _photo_changed(db, subject: ma.Subject, *, session, media_changed: bool) -> bool:
    """In the transaction that changes the photo: a profile merged meanwhile is refused, a typed address is cleared,
    and the profile's version moves on. Returns whether a typed address was cleared."""
    from core.horse_scope import HORSE_NOT_FOUND, NOT_MERGED
    # ``id`` is projected so that a horse with neither optional field still reads as a row, not as {}.
    horse = await db.horses.find_one({"id": subject.subject_id},
                                     {"_id": 0, "id": 1, "photo_url": 1, "lifecycle_state": 1}, session=session)
    if horse is None:
        raise HTTPException(404, HORSE_NOT_FOUND)
    horse_profile_writes.refuse_merged_profile(horse)
    typed = bool(horse.get("photo_url"))
    if media_changed or typed:
        change: Dict[str, Any] = {"$inc": {horse_profile_writes.VERSION_FIELD: 1}}
        if typed:
            change["$set"] = {"photo_url": None}
        await db.horses.update_one({"id": subject.subject_id, **NOT_MERGED}, change, session=session)
    return typed


SPEC = ma.Spec(subject_type="horse", slot="profile_photo", kind="image", storage_kind="horse_photo", single=True,
               renditions=(DISPLAY, THUMB), statement=NO_PERSON, enabled=enabled, writer=_editable,
               audit_action="horse.photo", audit_resource_type="horse_photo", on_current_changed=_photo_changed)


def _statement() -> Dict[str, str]:
    return {"key": NO_PERSON.key, "text": NO_PERSON.text}


def none_block(can_edit: bool) -> Dict[str, Any]:
    return {"source": "none", "kind": None, "media_id": None, "width": None, "height": None, "uploaded_at": None,
            "can_edit": can_edit, "statement": _statement()}


async def apply_list(db, user: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The horse list: each horse with a photo gets its thumbnail link as ``photo_url``. Off: ``rows`` as given."""
    if not enabled():
        return rows
    links = await ma.links_for(db, SPEC, [row.get("id") for row in rows], THUMB.name)
    return [{**row, "photo_url": links[row["id"]]["url"]} if row.get("id") in links else row for row in rows]


async def apply_single(db, user: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """One horse: its display link as ``photo_url`` and the ``photo`` block. Off: ``row`` as given."""
    if not enabled() or not row:
        return row
    link = (await ma.links_for(db, SPEC, [row.get("id")], DISPLAY.name)).get(row.get("id"))
    can_edit = await horse_profile_writes.may_edit_profile(db, user, row.get("id"))
    if link:
        block = {"source": "uploaded", "kind": link["kind"], "media_id": link["media_id"], "width": link["width"],
                 "height": link["height"], "uploaded_at": link["uploaded_at"], "can_edit": can_edit,
                 "statement": _statement()}
        return {**row, "photo_url": link["url"], "photo": block}
    if row.get("photo_url"):
        block = {**none_block(can_edit), "source": "typed", "kind": "image"}
        return {**row, "photo": block}
    return {**row, "photo_url": None, "photo": none_block(can_edit)}
