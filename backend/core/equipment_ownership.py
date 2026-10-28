"""Who owns an equipment item, kept on the item's own record (founder B7, 27 Oct).

Behind ``FACILITY_FEATURES=equipment_owner``; off by default, so nothing here
changes behaviour until it is named.

FOUNDER_ROW_DECISIONS_2026-10-27, B7: "Each physical item has one canonical
equipment record, owned by whoever owns the item: the barn for barn property,
the client for client-owned tack. Tack setups, loans and horse equipment link
to that record rather than copying it. The barn is custodian only for client
items, with the client's permission (QR-085)."

* The owner lives at the top level of the ``equipment_items`` document
  (``ownership``), never inside ``data``, so the feature-module edit path
  (which writes ``data`` only) cannot change it. It changes only through
  ``set_owner``: barn management, version-fenced, with history.
* A client's own tack is kept in their own tack list (core/owner_tack.py,
  founder 28 Oct: no barn acknowledgement, the record moves with them), never as
  a barn equipment record. So recording a client owner here is refused (409
  ``client_tack_is_owner_kept``) and every barn equipment record is barn
  property while the switch is on. Nothing is migrated.
* Loans (core/tack_loans.py) read the owner from the record instead of their
  own settings. A loan setting that names a client owner the record does not
  carry is left unresolved and still shown as that client's: the item is not
  lent, the barn does not take over its settings or reviews, and the record
  cannot be set to barn property over the claim (fail closed, never quietly
  barn property). The claimed client and custodians can still take a loan
  back and the client can correct a return.
* Loans and setups show the record's current name and owner; what they stored
  at the time stays as history.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument

from core.tenancy import resolve_barn_id

FEATURE = "equipment_owner"
MANAGERS = {"admin", "barn_owner", "barn_manager"}
KINDS = ("barn", "client")
MAX_HISTORY = 100
CLIENT_UNDECIDED = ("A client's own tack is kept in their own tack list, not as a barn equipment record "
                    "(founder B7, 28 Oct). Every barn equipment record is barn property.")
UNAVAILABLE = {
    "client_ownership": CLIENT_UNDECIDED,
    "cross_barn_records": "A client's own tack moves with them in their own tack list, not as a barn record.",
    "horse_equipment_link": "Horse equipment lists are not linked to equipment records yet.",
    "inventory_link": "Inventory and restock requests are not linked to equipment records yet.",
}
UNRESOLVED = ("This item's loan settings name a client owner that is not recorded on the item itself. It is not "
              "lent, and the barn does not take over its settings, until its owner is recorded on the item.")


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str(user.get("role") or "").strip().lower()


def record_owner(item: Dict[str, Any]) -> Dict[str, Any]:
    """The owner the item's record carries; a record with none is barn property."""
    own = item.get("ownership") if isinstance(item.get("ownership"), dict) else {}
    kind = own.get("kind") if own.get("kind") in KINDS else "barn"
    owner = own.get("owner") if kind == "client" and isinstance(own.get("owner"), dict) else None
    return {"kind": kind, "owner": owner, "version": own.get("version") or 0, "since": own.get("since")}


def owner_label(item: Dict[str, Any]) -> str:
    rec = record_owner(item)
    return f"Owned by {(rec['owner'] or {}).get('name') or 'a client'}" if rec["kind"] == "client" else "Barn property"


def apply_to_profile(profile: Dict[str, Any], item: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Loan settings with the owner taken from the item's record (switch on); unchanged otherwise."""
    if not enabled() or item is None:
        return profile
    rec = record_owner(item)
    out = {**profile, "ownership": rec["kind"], "owner": rec["owner"], "item_name": item_name(item)}
    if unresolved_claim(profile, item):
        # Still the client's as far as anyone is shown; only lending and the barn's say are withheld.
        out.update(ownership="client", owner=profile.get("owner"), loanable=False, ownership_unresolved=True)
    return out


def unresolved_claim(profile: Optional[Dict[str, Any]], item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The client a loan setting names when the item's record does not carry them, else None."""
    claimed = (profile or {}).get("owner") if (profile or {}).get("ownership") == "client" else None
    if not isinstance(claimed, dict) or not claimed.get("id"):
        return None
    rec = record_owner(item)
    return None if rec["kind"] == "client" and (rec["owner"] or {}).get("id") == claimed["id"] else claimed


def item_name(item: Dict[str, Any]) -> str:
    return str((item.get("data") or {}).get("name") or "Equipment item")


async def _item(db, barn_id: str, item_id: Any) -> Dict[str, Any]:
    if not isinstance(item_id, str) or not item_id.strip() or len(item_id) > 128:
        raise HTTPException(422, "item_id is required.")
    item = await db.equipment_items.find_one({"id": item_id, "barn_id": barn_id, "archived_at": {"$exists": False}},
                                             {"_id": 0})
    if not item:
        raise HTTPException(404, "Equipment item not found")
    return item


def view(item: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    rec = record_owner(item)
    history = ((item.get("ownership") or {}).get("history") or [])[-20:] if isinstance(item.get("ownership"), dict) else []
    return {"item_id": item["id"], "item_name": item_name(item), "kind": rec["kind"], "owner": rec["owner"],
            "label": owner_label(item), "version": rec["version"], "since": rec["since"],
            "may_set": _role(user) in MANAGERS, "history": history}


async def get(db, user: Dict[str, Any], item_id: str) -> Dict[str, Any]:
    return view(await _item(db, resolve_barn_id(user), item_id), user)


async def set_owner(db, user: Dict[str, Any], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    barn_id = resolve_barn_id(user)
    item = await _item(db, barn_id, item_id)
    if _role(user) not in MANAGERS:
        raise HTTPException(403, "Only barn management records who owns an item.")
    current = record_owner(item)
    version = body.get("version")
    if type(version) is not int or version != current["version"]:
        raise HTTPException(409, {"code": "ownership_changed", "message": "This item's owner changed. Review it first.",
                                  "current": view(item, user)})
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, "kind must be barn or client.")
    if kind == "client":
        raise HTTPException(409, {"code": "client_tack_is_owner_kept", "message": CLIENT_UNDECIDED})
    from core import tack_loans
    claim = unresolved_claim(await db[tack_loans.PROFILES].find_one({"barn_id": barn_id, "item_id": item["id"]}, {"_id": 0}), item)
    if claim:
        raise HTTPException(409, {"code": "ownership_unresolved", "message": "This item's loan settings name "
                                  f"{claim.get('name') or 'a client'} as its owner. It is not recorded as barn property "
                                  "over that claim; " + CLIENT_UNDECIDED})
    if current["kind"] == "barn" and current["version"]:
        return view(item, user)  # already recorded as barn property: nothing to write
    if current["kind"] != kind and await tack_loans.active_loan(db, barn_id, item["id"]):
        raise HTTPException(409, {"code": "on_loan", "message": "Record the return before changing who owns this item."})
    now = _now()
    actor = {"id": user.get("id"), "name": user.get("full_name") or user.get("email") or "Barn management"}
    old = item.get("ownership") if isinstance(item.get("ownership"), dict) else {}
    entry = {"at": now, "by": actor, "kind": kind, "owner_id": None, "previous_kind": current["kind"]}
    ownership = {"kind": kind, "owner": None, "version": current["version"] + 1, "since": now, "by": actor,
                 "history": [*(old.get("history") or []), entry][-MAX_HISTORY:]}
    fence = {"id": item["id"], "barn_id": barn_id, "archived_at": {"$exists": False}}
    fence.update({"ownership.version": current["version"]} if current["version"] else {"ownership.version": {"$exists": False}})
    saved = await db.equipment_items.find_one_and_update(fence, {"$set": {"ownership": ownership}},
                                                         projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise HTTPException(409, {"code": "ownership_changed", "message": "This item's owner changed. Review it first."})
    return view(saved, user)


async def unresolved(db, user: Dict[str, Any]) -> list:
    """Items whose loan settings name a client owner their record does not carry."""
    from core import tack_loans
    barn_id = resolve_barn_id(user)
    claims = await db[tack_loans.PROFILES].find({"barn_id": barn_id, "ownership": "client"},
                                                {"_id": 0, "item_id": 1, "ownership": 1, "owner": 1}).to_list(2000)
    items = await current_items(db, barn_id, [c["item_id"] for c in claims])
    out = []
    for c in claims:
        claim = unresolved_claim(c, items.get(c["item_id"]) or {"id": c["item_id"]})
        if claim:
            out.append({"item_id": c["item_id"], "claimed_owner_name": claim.get("name") or "a client"})
    return out


async def current_items(db, barn_id: str, item_ids) -> Dict[str, Dict[str, Any]]:
    """id -> the item's current record (archived ones included, for history)."""
    ids = sorted({i for i in item_ids if i})
    if not ids:
        return {}
    rows = await db.equipment_items.find({"barn_id": barn_id, "id": {"$in": ids}},
                                         {"_id": 0, "id": 1, "data.name": 1, "ownership": 1, "archived_at": 1}).to_list(len(ids))
    return {r["id"]: r for r in rows}


def linked_view(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What a loan or setup shows of the item it links to: the record's current name and owner."""
    if item is None:
        return None
    rec = record_owner(item)
    return {"name": item_name(item), "owner_kind": rec["kind"], "owner_label": owner_label(item),
            "archived": bool(item.get("archived_at"))}
