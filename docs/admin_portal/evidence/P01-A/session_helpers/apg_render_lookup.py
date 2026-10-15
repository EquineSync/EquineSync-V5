"""Print the Gate D staging service id or its DB_NAME. Reads RENDER_API_KEY from the environment.

Usage: apg_render_lookup.py service <api-host>   -> prints "<id>\t<name>" for the service whose URL host matches
       apg_render_lookup.py dbname <service-id>  -> prints the service's DB_NAME
       apg_render_lookup.py mongo-url <service-id> -> prints MONGO_URL, for capture into a variable only
Exit 1 with a short reason on any failure. Never prints the key.
"""
import json
import os
import sys
import urllib.request
from urllib.parse import urlparse


def get(path):
    req = urllib.request.Request("https://api.render.com/v1" + path,
                                 headers={"Authorization": "Bearer " + os.environ["RENDER_API_KEY"],
                                          "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def main():
    mode, arg = sys.argv[1], sys.argv[2]
    try:
        if mode == "service":
            hits = []
            for row in get("/services?limit=100"):
                svc = row.get("service") or {}
                url = (svc.get("serviceDetails") or {}).get("url") or ""
                if (urlparse(url).hostname or "") == arg:
                    hits.append((svc.get("id"), svc.get("name")))
            if len(hits) != 1:
                print(f"expected exactly one service for {arg}, found {len(hits)}", file=sys.stderr)
                return 1
            print(f"{hits[0][0]}\t{hits[0][1]}")
        elif mode == "dbname":
            vals = [e["envVar"]["value"] for e in get(f"/services/{arg}/env-vars?limit=100")
                    if (e.get("envVar") or {}).get("key") == "DB_NAME"]
            if not vals or not vals[0]:
                print("DB_NAME is not set directly on the service (an env group?)", file=sys.stderr)
                return 1
            print(vals[0])
        elif mode == "mongo-url":
            # Printed only into a $(...) capture by the setup helper; never echoed.
            vals = [e["envVar"]["value"] for e in get(f"/services/{arg}/env-vars?limit=100")
                    if (e.get("envVar") or {}).get("key") == "MONGO_URL"]
            if not vals or not vals[0]:
                print("MONGO_URL is not set directly on the service", file=sys.stderr)
                return 1
            print(vals[0])
        elif mode == "logs":
            # logs <service-id> <startISO> <endISO> <text>: count and print log lines containing <text>.
            sid, start, end, text = arg, sys.argv[3], sys.argv[4], sys.argv[5]
            owner = get(f"/services/{sid}").get("ownerId")
            from urllib.parse import urlencode
            hits, scanned, q = [], 0, {"ownerId": owner, "resource": sid, "startTime": start, "endTime": end,
                                       "text": text, "limit": 100, "direction": "forward"}
            for _ in range(20):
                page = get("/logs?" + urlencode(q))
                rows = page.get("logs") or []
                scanned += len(rows)
                hits += [(r.get("timestamp"), (r.get("message") or "")[:300]) for r in rows if text in (r.get("message") or "")]
                if not page.get("hasMore") or not page.get("nextStartTime"):
                    break
                q["startTime"], q["endTime"] = page["nextStartTime"], page.get("nextEndTime", end)
            print(f"log lines returned for text filter: {scanned}; lines containing '{text}': {len(hits)}")
            for ts, msg in hits:
                print(f"  {ts}  {msg}")
        else:
            return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Render lookup failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
