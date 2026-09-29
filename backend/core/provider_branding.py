"""Branded invoices and receipts (FD-2026-09-28-38 item 6).

A provider on the Provider plan keeps a branding record: the business name
their clients know, a tagline, a footer (address, licence, contact), and a
logo stored through the same upload-intent path as provider documents. Every
invoice created while the plan is active carries a snapshot of the names and
footer, so the receipt shows what the provider had at the time; the logo is
read through a short-lived URL when the owner opens the invoice. Off the plan
the provider's account name stands alone, as today.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException

from storage import UploadIntent, build_key, get_provider, validate_upload

COLLECTION = "provider_branding"
CAPABILITY = "branded_invoices"
STORAGE_KIND = "provider_logo"
UPLOAD_TTL_MINUTES = 15
READ_TTL_MINUTES = 60
SNAPSHOT_FIELDS = ("business_name", "tagline", "footer")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    row = row or {}
    return {
        "business_name": row.get("business_name"),
        "tagline": row.get("tagline"),
        "footer": row.get("footer"),
        "logo": ({"mime_type": (row.get("logo") or {}).get("mime_type"), "status": (row.get("logo") or {}).get("status"),
                  "filename": (row.get("logo") or {}).get("filename")} if row.get("logo") else None),
        "updated_at": row.get("updated_at"),
    }


async def get_branding(db, provider_user_id: str) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"provider_user_id": provider_user_id}, {"_id": 0})


async def upsert_text(db, user: Dict[str, Any], *, business_name: Optional[str], tagline: Optional[str],
                      footer: Optional[str]) -> Dict[str, Any]:
    now = _now_iso()
    update = {
        "business_name": (business_name or "").strip()[:120] or None,
        "tagline": (tagline or "").strip()[:160] or None,
        "footer": (footer or "").strip()[:400] or None,
        "updated_at": now,
    }
    existing = await get_branding(db, user["id"])
    if existing:
        await db[COLLECTION].update_one({"provider_user_id": user["id"]}, {"$set": update})
        return {**existing, **update}
    row = {"provider_user_id": user["id"], "logo": None, "created_at": now, **update}
    await db[COLLECTION].insert_one(dict(row))
    return row


async def logo_upload_intent(db, user: Dict[str, Any], *, filename: str, mime_type: str, byte_size: int) -> Dict[str, Any]:
    validate_upload(STORAGE_KIND, mime_type, byte_size)
    clean = "".join(ch for ch in (filename or "logo") if ch.isalnum() or ch in "._-")[:80] or "logo"
    barn_id = user.get("barn_id") or "primary"
    key = build_key("default", STORAGE_KIND, f"provider-{user.get('id')}/branding", clean, barn_id=barn_id)
    intent: UploadIntent = get_provider().prepare_upload(key=key, mime=mime_type, byte_size=byte_size, ttl_minutes=UPLOAD_TTL_MINUTES)
    now = _now_iso()
    logo = {"storage_key": intent.storage_key, "storage_provider": get_provider().name(), "mime_type": mime_type,
            "byte_size": int(byte_size), "filename": clean, "status": "pending", "created_at": now, "uploaded_at": None}
    existing = await get_branding(db, user["id"])
    if existing:
        await db[COLLECTION].update_one({"provider_user_id": user["id"]}, {"$set": {"logo": logo, "updated_at": now}})
    else:
        await db[COLLECTION].insert_one({"provider_user_id": user["id"], "business_name": None, "tagline": None, "footer": None,
                                         "logo": logo, "created_at": now, "updated_at": now})
    return {"upload": {"upload_url": intent.upload_url, "upload_method": intent.upload_method,
                       "expires_at": intent.expires_at, "mime_type": mime_type}}


async def confirm_logo(db, user: Dict[str, Any], *, byte_size: Optional[int] = None) -> Dict[str, Any]:
    row = await get_branding(db, user["id"])
    logo = (row or {}).get("logo")
    if not logo:
        raise HTTPException(404, "No logo upload to confirm")
    if byte_size is not None and int(byte_size) != int(logo.get("byte_size") or 0):
        raise HTTPException(409, "Uploaded size does not match the intent")
    logo = {**logo, "status": "uploaded", "uploaded_at": _now_iso()}
    await db[COLLECTION].update_one({"provider_user_id": user["id"]}, {"$set": {"logo": logo, "updated_at": _now_iso()}})
    return safe({**row, "logo": logo})


async def remove_logo(db, user: Dict[str, Any]) -> Dict[str, Any]:
    row = await get_branding(db, user["id"])
    if row:
        await db[COLLECTION].update_one({"provider_user_id": user["id"]}, {"$set": {"logo": None, "updated_at": _now_iso()}})
    return safe({**(row or {}), "logo": None})


def logo_read_url(row: Optional[Dict[str, Any]]) -> Optional[str]:
    logo = (row or {}).get("logo") or {}
    if logo.get("status") != "uploaded" or not logo.get("storage_key"):
        return None
    try:
        return get_provider().prepare_read(key=logo["storage_key"], ttl_minutes=READ_TTL_MINUTES)
    except Exception:
        return None


def snapshot(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What an invoice carries from the branding at creation: the names and
    footer, never the logo's storage key."""
    if not row:
        return None
    snap = {k: row.get(k) for k in SNAPSHOT_FIELDS if row.get(k)}
    if (row.get("logo") or {}).get("status") == "uploaded":
        snap["has_logo"] = True
    return snap or None
