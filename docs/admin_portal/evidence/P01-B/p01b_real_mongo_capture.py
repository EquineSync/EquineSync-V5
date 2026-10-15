"""Capture, against a real local MongoDB, the support_tickets find command the server receives for the
Assist account view and the ticket ids each account returns. Synthetic rows; ids and filters only."""
import asyncio, json, os, sys, uuid
from datetime import datetime, timezone
sys.path.insert(0, "."); sys.path.insert(0, "tests")
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017"); os.environ.setdefault("DB_NAME", "equinesync_test")
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import monitoring
from core import platform_assist as assist
from test_assist_ticket_linkage_p01b import SUPPORT, SAME_1, SAME_2, BARNS

ROWS = [
    {"id": "t-canonical", "submitter_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "new", "source": "pilot_support_form"},
    {"id": "t-user_id", "user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"},
    {"id": "t-created_by", "created_by_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"},
    {"id": "t-requester", "requester_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"},
    {"id": "t-both", "submitter_user_id": "fx-u-same-1", "user_id": "fx-u-same-1", "barn_id": "fx-b-1"},
    {"id": "t-contradictory", "submitter_user_id": "fx-u-same-2", "user_id": "fx-u-same-1", "barn_id": "fx-b-2"},
    {"id": "t-other", "submitter_user_id": "fx-u-same-2", "barn_id": "fx-b-2", "status": "new"},
]

class L(monitoring.CommandListener):
    def __init__(s): s.finds=[]
    def started(s, e):
        if e.command_name == "find" and e.command.get("find") == "support_tickets":
            s.finds.append({"filter": dict(e.command.get("filter") or {}), "projection": dict(e.command.get("projection") or {}), "limit": e.command.get("limit")})
    def succeeded(s, e): pass
    def failed(s, e): pass

async def run():
    lst = L(); client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000, event_listeners=[lst])
    name = f"equinesync_evidence_p01b_{uuid.uuid4().hex[:8]}"; db = client[name]
    try:
        await db.users.insert_many([dict(SUPPORT), dict(SAME_1), dict(SAME_2)])
        await db.barns.insert_many([dict(b) for b in BARNS])
        await db.support_tickets.insert_many([dict(r) for r in ROWS]); lst.finds.clear()
        v1 = await assist.account_view(db, "fx-u-same-1"); v2 = await assist.account_view(db, "fx-u-same-2")
        info = await client.server_info()
        return lst.finds, v1, v2, info["version"]
    finally:
        await client.drop_database(name); client.close()

finds, v1, v2, ver = asyncio.run(run())
ids1 = [t["id"] for t in v1["support_tickets"]]; ids2 = [t["id"] for t in v2["support_tickets"]]
sys.stdout.write(json.dumps({
    "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mongodb_server_version": ver,
    "database": "temporary, dropped after capture", "source_tree": "working tree of the P01-B branch; committed head named in the PR",
    "seeded_rows": [{k: v for k, v in r.items()} for r in ROWS],
    "support_tickets_find_commands_as_received_by_the_server": finds,
    "account_fx-u-same-1_ticket_ids": ids1, "account_fx-u-same-2_ticket_ids": ids2,
    "each_id_once": len(ids1) == len(set(ids1)) and len(ids2) == len(set(ids2)),
    "contradictory_row_on_canonical_account_only": ("t-contradictory" in ids2) and ("t-contradictory" not in ids1),
    "no_underscore_id_in_response": all("_id" not in t for t in v1["support_tickets"] + v2["support_tickets"]),
}, indent=1) + "\n")
