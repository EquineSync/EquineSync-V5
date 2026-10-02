"""One barn collection (F-25-3): copy each setup-wizard barn record onto its
``barns`` row. Dry run by default; ``--apply`` writes.

SR-04: a write to a production datastore runs only from code on
``release/production`` at a deployed commit. ``--apply`` refuses otherwise;
``--allow-unpromoted`` is the explicit override for staging and local use.

    cd backend && python -m scripts.unify_barn_collections            # dry run
    cd backend && python -m scripts.unify_barn_collections --apply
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
    ap.add_argument("--apply", action="store_true", help="Write the fields (default is a dry run).")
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
    from core.barn_unification import unify
    report = await unify(db, apply=args.apply)
    print(json.dumps(report, indent=2, default=str))
    touched = len(report["barns"])
    print(f"{'Applied' if args.apply else 'Dry run:'} {touched} barn(s) unified, "
          f"{report['platform_only_marked']} platform-only barn(s) marked, "
          f"{report['skipped_already_unified']} already unified, "
          f"{report['audit_rows_recorded_after_the_fact']} audit row(s) recorded after the fact."
          f"{'' if args.apply else ' Re-run with --apply to write.'}")


if __name__ == "__main__":
    asyncio.run(_main())
