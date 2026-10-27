"""An upload is confirmed against what the store holds (FF-31-R001), dormant.

Behind ``COMMS_FEATURES=verified_uploads``. A provider or horse document's
confirmation used to accept the client's word for its size; with the switch on
it asks the store (``storage.StorageProvider.stat``): the object must exist,
with exactly the size and type the upload intent declared. A store that cannot
answer refuses the confirmation (fail closed), and a store error asks the
client to retry. With the switch on the upload link also signs the exact
length, and the object's ETag is recorded at confirmation, so the confirmed
object can be told apart from a later PUT on the same link (the link lives
UPLOAD_TTL_MINUTES). Rows confirmed while the switch was off are not
re-verified. Malware scanning is not part of this: no scanning service is
chosen yet.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import HTTPException

from core import comms_features

VERIFIED_UPLOADS = "verified_uploads"


def enabled() -> bool:
    return comms_features.enabled(VERIFIED_UPLOADS)


def _mime(value: Any) -> str:
    return str(value or "").split(";", 1)[0].strip().lower()


async def require_stored_object(provider, key: str, *, byte_size: Any, mime: Any) -> Optional[Dict[str, Any]]:
    """None when the switch is off; otherwise the store's view of the object,
    or an HTTPException saying why the confirmation cannot stand."""
    if not enabled():
        return None
    try:
        stat = await provider.stat(key)
    except Exception:  # noqa: BLE001 - a store error is not a verdict on the file
        raise HTTPException(503, "The upload could not be checked just now. Try confirming again.") from None
    if stat is None:
        raise HTTPException(409, "This storage cannot verify uploads, so the upload cannot be confirmed.")
    if not stat.get("exists"):
        raise HTTPException(409, "The file has not finished uploading.")
    try:
        size = int(stat.get("size"))
    except (TypeError, ValueError):
        size = -1
    # A missing type is a mismatch too: the check fails closed.
    if size != int(byte_size or 0) or not _mime(stat.get("content_type")) or _mime(stat.get("content_type")) != _mime(mime):
        raise HTTPException(409, "The uploaded file does not match the upload that was started.")
    return stat


def signed_length_kwargs(byte_size: int) -> Dict[str, Any]:
    """For the verified document surfaces only: with the switch on, the upload
    link signs the exact length, so the store refuses any other size (the type
    is already signed). Other uploads never pass it."""
    return {"signed_length": int(byte_size)} if enabled() else {}
