#!/usr/bin/env python3
"""Read-only count: unfinished DocuSign envelopes, by the account they were sent from (the lead on #2077, 7792701322).

DocuSign sends this app updates only for the account it uses (``DOCUSIGN_ACCOUNT_ID``), and a void, a status check or
a lookup for an earlier send goes to that account too. An envelope sent from another account therefore stops getting
updates here once the account changes, and can't be checked or voided here. Run this before changing the account: every
unfinished envelope counted under ``this_account`` would be stranded by the change, and so would every send counted
under ``outcome_unknown``, so settle those first (let them finish, or void them).

It counts document requests, guardian copies included, whose status isn't final, by status, in one of four groups:
- ``this_account``: sent (``docusign_send.sent`` is present) from the account in ``DOCUSIGN_ACCOUNT_ID``;
- ``another_account``: sent from any other account. These no longer get updates here;
- ``no_account_on_record``: sent before sends recorded their account, so neither can be told;
- ``outcome_unknown`` (the lead, 7793093316): no envelope recorded, but an attempt in ``docusign_send.uncertain``. That
  send may have reached DocuSign, and it can be checked only in the account it was tried from.
A request sits in one group only: ``send`` empties ``uncertain`` in the same write that records an envelope, and a
request with an envelope recorded is counted by the account it was sent from even if an attempt is still listed.
The account is compared as the webhook check and the void compare it: exact, after trimming spaces. A status is read as
the app reads it (``local_status``, else ``status``, else "draft"); one the app doesn't know prints as "other".

It prints statuses and counts only: never names, ids, envelope ids or account numbers. It writes nothing and has no
apply step. It imports no app code and runs under ``python -I``; ``FINAL`` and ``OPEN`` restate the app's statuses,
and backend/tests/test_docusign_sending_account_count.py fails if they drift. It reads MONGO_URL, DB_NAME and
DOCUSIGN_ACCOUNT_ID from the environment: never put the connection string on a command line.
"""
from __future__ import annotations

import json
import os
import sys
import warnings
from collections import defaultdict

COLLECTION = "document_requests"
FINAL = frozenset({"completed", "declined", "voided", "expired"})   # core/signature_webhook_gate.TERMINAL
OPEN = ("draft", "sent", "viewed", "provider_attention")           # the rest of LOCAL_DOCUMENT_REQUEST_STATUSES
GROUPS = ("this_account", "another_account", "no_account_on_record", "outcome_unknown")
QUERY = {"$or": [{"docusign_send.sent": {"$type": "object"}}, {"docusign_send.uncertain.0": {"$exists": True}}]}
PROJECTION = {"_id": 0, "local_status": 1, "status": 1, "docusign_send.sent.account_id": 1,
              "docusign_send.uncertain.attempt_id": 1}   # only whether an attempt is listed: none of what it sent


def _group(row, in_use):
    sent = (row.get("docusign_send") or {}).get("sent")
    if not isinstance(sent, dict):
        return "outcome_unknown"   # matched by its listed attempt alone
    account = sent.get("account_id")
    account = str(account).strip() if account is not None else ""
    if not account:
        return "no_account_on_record"
    return "this_account" if account == in_use else "another_account"


def count(db, in_use):
    in_use = str(in_use or "").strip()
    out = {group: defaultdict(int) for group in GROUPS}
    for row in db[COLLECTION].find(QUERY, PROJECTION):
        status = row.get("local_status") or row.get("status") or "draft"
        if not isinstance(status, str):
            status = "other"
        if status in FINAL:
            continue
        out[_group(row, in_use)][status if status in OPEN else "other"] += 1
    return {**{group: dict(sorted(out[group].items())) for group in GROUPS},
            "totals": {group: sum(out[group].values()) for group in GROUPS}}


def main() -> int:
    from pymongo import MongoClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    in_use = (os.environ.get("DOCUSIGN_ACCOUNT_ID") or "").strip()
    if not url or not name or not in_use:
        print("Set MONGO_URL, DB_NAME and DOCUSIGN_ACCOUNT_ID", file=sys.stderr)
        return 2
    client = None
    try:  # a client parses the URL and can quote part of it: reported by type only
        with warnings.catch_warnings():  # pymongo warns about a bad URL option by quoting its value
            warnings.simplefilter("ignore")
            client = MongoClient(url, serverSelectionTimeoutMS=5000)
        print(json.dumps(count(client[name], in_use), indent=2, sort_keys=True))
    except Exception as exc:  # never echo a value
        print(f"Count failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
