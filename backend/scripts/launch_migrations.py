"""Launch-scope migrations and backfills runner (FD-2026-09-09-02, -25).

Dry run by default: sizes every category and lists unresolved rows without
writing. ``--apply`` performs the idempotent migrations in
core/launch_migrations.py. Never point this at production without the
founder's go: the read-only mongosh script
scripts/launch_migration_sizing_audit.js gives the same counts first.

    cd backend
    python scripts/launch_migrations.py                     # dry run, all categories
    python scripts/launch_migrations.py --category staff_identity --category staff_tasks
    python scripts/launch_migrations.py --apply --json report.json

Environment: MONGO_URL and DB_NAME (backend/.env is loaded).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
load_dotenv(BACKEND / ".env")

from core import launch_migrations  # noqa: E402


def _print_summary(result: dict) -> None:
    mode = "DRY RUN" if result["dry_run"] else "APPLIED"
    print(f"Launch migrations — {mode} at {result['generated_at']}")
    for name, report in result["reports"].items():
        extra = ""
        if name == "staff_identity":
            extra = " " + json.dumps(report.get("by_collection", {}))
        if name == "limited_trial":
            extra = f" already_expired={report.get('already_expired', 0)}"
        if name == "leasee_access":
            extra = f" lessee_signups={report.get('lessee_signups', 0)} lessee_grants={report.get('lessee_grants', 0)}"
        print(f"  {name:20s} scanned={report['scanned']:6d} migrated={report['migrated']:6d} "
              f"already={report.get('skipped_already', 0):5d} unresolved={len(report['unresolved']):5d}{extra}")
        for item in report["unresolved"][:20]:
            print(f"      - {json.dumps(item)}")
        if len(report["unresolved"]) > 20:
            print(f"      ... {len(report['unresolved']) - 20} more")
    ready = result.get("payroll_name_filter_retirement_ready")
    print(f"  payroll staff-name filter retirement ready: {ready}")


async def _main(args: argparse.Namespace) -> int:
    from motor.motor_asyncio import AsyncIOMotorClient

    mongo_url = os.environ.get("MONGO_URL")
    db_name = os.environ.get("DB_NAME")
    if not mongo_url or not db_name:
        print("MONGO_URL and DB_NAME are required", file=sys.stderr)
        return 2
    client = AsyncIOMotorClient(mongo_url)
    try:
        db = client[db_name]
        result = await launch_migrations.run(db, args.category or None, dry_run=not args.apply)
    finally:
        client.close()
    _print_summary(result)
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        print(f"  report written to {args.json}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--category", action="append", choices=list(launch_migrations.CATEGORIES),
                        help="run only this category (repeatable); default: all")
    parser.add_argument("--apply", action="store_true", help="write the migrations (default is a dry run)")
    parser.add_argument("--json", help="also write the full report to this path")
    args = parser.parse_args()
    return asyncio.run(_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
