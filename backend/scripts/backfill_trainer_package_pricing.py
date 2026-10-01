"""Write the FD-2026-09-27-37 pricing fields onto trainer packages stored
before fee-inclusive pricing.

Decision 5 of FD-2026-09-27-37 (27 Sep 2026): a package created before the
change stored a float `price` at the old provider schedule, and that stored
price IS the trainer's proceeds. The API already reads such rows that way
(core.trainer_billing_packages.with_pricing), so nothing is wrong before this
runs; the backfill makes the stored document unambiguous by writing
`trainer_proceeds_cents`, `platform_service_fee_cents`, `package_price_cents`
and setting `price` to the Package Price in dollars.

    python -m scripts.backfill_trainer_package_pricing            # dry run, prints the plan
    python -m scripts.backfill_trainer_package_pricing --apply    # writes, audited
    python -m scripts.backfill_trainer_package_pricing --recompute [--apply]
        # F-26-8 (Directive 26, 29 Sep 2026): re-derive the stored fee and
        # Package Price on EVERY package from its proceeds under the current
        # schedule. Needed whenever the schedule changes (the $2.00 minimum of
        # FD-2026-09-28-39 left Consult stored at $1.07 while it charged $3.00).
        # Rows already matching are left alone and reported as unchanged.

Without --recompute only rows with no `trainer_proceeds_cents` are touched;
running it twice is a no-op. The floor ($10) is NOT applied to existing rows
(decision 6 grandfathers them until edited).
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from core.trainer_billing_packages import package_pricing, proceeds_cents_for  # noqa: E402


def promoted_tree_problem() -> str | None:
    """SR-04 (Cowork, accepted by the founder 29 Sep 2026): a script that
    writes to a production datastore runs only from code on
    `release/production` at a deployed commit, never from a local working
    tree. Returns a reason to refuse, or None when HEAD is an ancestor of
    origin/release/production with a clean tree. F-26-8 is why: a dry run
    from an unpromoted tree printed exactly the expected plan."""
    import subprocess
    try:
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "backend"], capture_output=True, text=True, cwd=ROOT, timeout=20).stdout.strip()
        if dirty:
            return "the working tree has uncommitted changes under backend/"
        subprocess.run(["git", "fetch", "-q", "origin", "release/production"], capture_output=True, text=True, cwd=ROOT, timeout=60)
        rc = subprocess.run(["git", "merge-base", "--is-ancestor", "HEAD", "origin/release/production"], capture_output=True, text=True, cwd=ROOT, timeout=20).returncode
        if rc != 0:
            return "HEAD is not an ancestor of origin/release/production; check out the deployed commit first"
        return None
    except Exception as ex:  # git unavailable or no remote: refuse rather than guess
        return f"could not verify the tree against release/production ({type(ex).__name__})"


def plan_for(package: dict) -> dict:
    pricing = package_pricing(proceeds_cents_for(package))
    return {
        "trainer_proceeds_cents": pricing["trainer_proceeds_cents"],
        "platform_service_fee_cents": pricing["platform_service_fee_cents"],
        "platform_service_fee_bps": pricing["platform_service_fee_bps"],
        "package_price_cents": pricing["package_price_cents"],
        "price": round(pricing["package_price_cents"] / 100, 2),
        "legacy_price": package.get("price"),
        "pricing_version": "fd37-fee-inclusive",
        "pricing_backfilled_at": datetime.now(timezone.utc).isoformat(),
    }


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="Write the fields (default is a dry run).")
    ap.add_argument("--recompute", action="store_true",
                    help="Re-derive fee and Package Price on every package from its proceeds under the current schedule (F-26-8).")
    ap.add_argument("--allow-unpromoted", action="store_true",
                    help="Staging only: apply from a tree that is not on release/production (SR-04 otherwise refuses).")
    args = ap.parse_args()
    if args.apply and not args.allow_unpromoted:
        refuse = promoted_tree_problem()
        if refuse:
            print(f"REFUSED (SR-04): {refuse}", file=sys.stderr)
            sys.exit(3)

    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    db = client[os.environ.get("DB_NAME") or "equinesync"]
    query = {} if args.recompute else {"trainer_proceeds_cents": {"$exists": False}}
    rows = await db.trainer_packages.find(
        query,
        {"_id": 0, "id": 1, "name": 1, "price": 1, "trainer_user_id": 1, "trainer_proceeds_cents": 1,
         "platform_service_fee_cents": 1, "package_price_cents": 1},
    ).to_list(length=10_000)
    if not rows:
        print("Nothing to backfill: every trainer package already stores trainer_proceeds_cents.")
        return
    unchanged = 0
    for row in rows:
        plan = plan_for(row)
        if args.recompute and row.get("trainer_proceeds_cents") is not None and \
                row.get("platform_service_fee_cents") == plan["platform_service_fee_cents"] and \
                row.get("package_price_cents") == plan["package_price_cents"]:
            unchanged += 1
            continue
        if args.recompute and row.get("trainer_proceeds_cents") is not None:
            plan["legacy_price"] = row.get("price")
            plan["pricing_version"] = "fd39-fee-inclusive"
        print(f"{row['id']}  {row.get('name')!r}: stored price ${row.get('price')} -> proceeds "
              f"{plan['trainer_proceeds_cents']}c, fee {plan['platform_service_fee_cents']}c, "
              f"package price ${plan['price']:.2f}")
        if args.apply:
            await db.trainer_packages.update_one({"id": row["id"]}, {"$set": plan})
            # F-26-1 (Directive 26, 27 Sep 2026): the same vocabulary the rest
            # of audit_log uses (core/audit.build_entry, scripts/set_display_name.py).
            await db.audit_log.insert_one({
                "ts": datetime.now(timezone.utc).isoformat(),
                "action": "admin.trainer_package.pricing_recomputed" if args.recompute else "admin.trainer_package.pricing_backfilled",
                "actor_email": "(cli)",
                "actor_role": "(cli)",
                "resource_type": "trainer_package",
                "resource_id": row["id"],
                "outcome": "success",
                "metadata": {
                    **{k: plan[k] for k in ("legacy_price", "trainer_proceeds_cents", "platform_service_fee_cents", "package_price_cents")},
                    # A recompute exists because of FD-39 (one schedule, $2 minimum);
                    # the first backfill was FD-37 decision 5 (Cowork note, 30 Sep).
                    "decision": "FD-2026-09-28-39" if args.recompute else "FD-2026-09-27-37 decision 5",
                    "script": "scripts/backfill_trainer_package_pricing.py",
                },
            })
    touched = len(rows) - unchanged
    print(f"{'Applied' if args.apply else 'Dry run:'} {touched} package(s) {'recomputed' if args.recompute else 'backfilled'}"
          f"{f', {unchanged} already current' if unchanged else ''}.{'' if args.apply else ' Re-run with --apply to write.'}")


if __name__ == "__main__":
    asyncio.run(_main())
