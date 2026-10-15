"""Capture, against a real local MongoDB, the find command the server receives for the owner lookup
and the resulting horse-view flags. Synthetic fixtures; secrets are SENTINEL markers; the capture
stores filters, projections and flags only."""
import asyncio, copy, json, os, sys, uuid, subprocess
from datetime import datetime, timezone
sys.path.insert(0, "."); sys.path.insert(0, "tests")
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017"); os.environ.setdefault("DB_NAME", "equinesync_test")
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import monitoring
from core import platform_assist as assist
from core import horse_ledger_grants as hlg
from core.helpers import USER_SECRET_FIELDS
from test_assist_query_projection_p01a import SUPPORT, SECRET_USER, OWNER, BARN, HORSE, SUBSCRIPTION

class L(monitoring.CommandListener):
    def __init__(s): s.finds=[]
    def started(s, e):
        if e.command_name=="find": s.finds.append({"collection": e.command.get("find"), "filter": dict(e.command.get("filter") or {}), "projection": dict(e.command.get("projection") or {})})
    def succeeded(s,e): pass
    def failed(s,e): pass

async def run():
    lst=L(); client=AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000, event_listeners=[lst])
    name=f"equinesync_evidence_p01i_{uuid.uuid4().hex[:8]}"; db=client[name]
    try:
        minor={**copy.deepcopy(OWNER), "minor_status": "minor_13_to_17", "password_hash": "SENTINEL-x", "mfa_secret": "SENTINEL-y"}
        adult={**copy.deepcopy(OWNER), "id": "fx-u-owner-adult", "email": "adult@fixtures.equinesync.invalid", "minor_status": "adult"}
        await db.users.insert_many([dict(SUPPORT), copy.deepcopy(SECRET_USER), minor, adult])
        await db.barns.insert_one(dict(BARN)); await db.horses.insert_many([dict(HORSE), {**HORSE, "id": "fx-h-2", "primary_owner_id": "fx-u-owner-adult"}])
        await db.subscriptions.insert_one(dict(SUBSCRIPTION)); lst.finds.clear()
        v1=await assist.horse_view(db, "fx-h-1"); v2=await assist.horse_view(db, "fx-h-2"); raw=await hlg.horse_owner_user(db, dict(HORSE))
        info=await client.server_info()
        return lst.finds, v1, v2, raw, info["version"]
    finally:
        await client.drop_database(name); client.close()

finds, v1, v2, raw, ver = asyncio.run(run())
owner_finds=[f for f in finds if f["collection"]=="users" and f["filter"].get("id") in ("fx-u-owner","fx-u-owner-adult")]
forbidden=(set(USER_SECRET_FIELDS)|set(assist.SENSITIVE_KEYS))-{"_id"}
user_finds=[f for f in finds if f["collection"]=="users"]
def safe(p): return p.get("_id")==0 and bool([k for k in p if k!="_id"]) and all(v==1 for k,v in p.items() if k!="_id") and not forbidden.intersection(p)
out={
 "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
 "mongodb_server_version": ver, "database": "temporary, dropped after capture",
 "source_tree": "working tree of the P01-I branch; committed head named in the PR",
 "owner_lookup_find_commands_as_received_by_the_server": owner_finds,
 "users_find_count": len(user_finds),
 "users_find_projections": [f["projection"] for f in user_finds],
 "all_users_find_projections_inclusion_only_and_secret_free": all(safe(f["projection"]) for f in user_finds),
 "horse_view_fx-h-1_minor_owner_includes_minor_data": v1["includes_minor_data"],
 "horse_view_fx-h-2_adult_owner_includes_minor_data": v2["includes_minor_data"],
 "owner_summary_fields_in_response": sorted(v1["owner"].keys()),
 "raw_owner_row_fields_returned_to_the_helper": sorted(raw.keys()),
 "sentinel_in_views_or_raw": "SENTINEL" in json.dumps([v1, v2, raw], default=str),
}
sys.stdout.write(json.dumps(out, indent=1)+"\n")
