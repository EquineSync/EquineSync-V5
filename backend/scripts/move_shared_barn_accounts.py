"""Move the accounts still in the old shared barn into their own workspaces
(FD-2026-10-04-46; closes F-30-1, F-30-4a, F-30-4c and F-30-6 for existing
accounts).

Until FD-2026-10-02-44 every public signup, and the platform's own staff
accounts, were written into one barn, ``primary``, which has no barn record.
New signups no longer go there. This gives each non-suspended account already
in it the private workspace a new signup gets. Suspended accounts are left
alone. Staff-role accounts are reported, not moved.

Dry run by default: it prints ids, roles and counts and writes nothing.
``--apply`` updates each user (guarded on the value read), writes one audit
row per account (SR-05) and refreshes that account's membership row.

SR-04: ``--apply`` refuses unless HEAD is on ``release/production`` with a
clean tree; ``--allow-unpromoted`` is the explicit override for staging and
local use. It stops without moving anyone if the shared barn holds working
records (horses, riders, invoices and the like).

    cd backend && python -m scripts.move_shared_barn_accounts
    cd backend && python -m scripts.move_shared_barn_accounts --apply
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="Move the accounts (default is a dry run).")
    ap.add_argument("--allow-unpromoted", action="store_true",
                    help="Staging and local only: skip the release/production check.")
    args = ap.parse_args()
    if args.apply and not args.allow_unpromoted:
        from scripts.backfill_trainer_package_pricing import promoted_tree_problem
        refuse = promoted_tree_problem()
        if refuse:
            print(f"REFUSED (SR-04): {refuse}")
            sys.exit(3)
    from core.db import db
    from core.barn_joining import move_shared_barn_accounts

    report = await move_shared_barn_accounts(db, apply=args.apply)
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["blocked_by_barn_records"]:
        print("STOPPED: the shared barn holds working records; nobody was moved.")
        sys.exit(2)
    word = "Applied" if args.apply else "Dry run"
    print(f"{word}: {len(report['moved'])} account(s) moved, {len(report['skipped_suspended'])} suspended left in place, "
          f"{len(report['skipped_staff_role'])} staff-role account(s) reported.")


if __name__ == "__main__":
    asyncio.run(_main())
