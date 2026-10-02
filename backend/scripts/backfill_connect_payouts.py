"""Record a connected account's past payouts, read from Stripe (F-25-10).

The same backfill as ``POST /admin/billing/payouts/backfill``, for an operator
with shell access rather than an admin session. Dry run by default: it lists
what Stripe returns and writes nothing. ``--apply`` records each payout through
the webhook's own recorder and writes one audit row.

SR-04: ``--apply`` refuses unless HEAD is on ``release/production`` with a clean
tree; ``--allow-unpromoted`` is the explicit override for staging and local use.
Needs Payouts read on the platform key. Reads Stripe, never writes to it.

    cd backend && python -m scripts.backfill_connect_payouts --account acct_...
    cd backend && python -m scripts.backfill_connect_payouts --account acct_... --apply
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")


def _mask(value) -> str:
    text = str(value or "")
    return f"{text[:8]}..." if len(text) > 8 else text


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--account", required=True, help="The connected account id (acct_...).")
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--apply", action="store_true", help="Record the payouts (default is a dry run).")
    ap.add_argument("--allow-unpromoted", action="store_true",
                    help="Staging and local only: skip the release/production check.")
    args = ap.parse_args()
    if args.apply and not args.allow_unpromoted:
        from scripts.backfill_trainer_package_pricing import promoted_tree_problem
        refuse = promoted_tree_problem()
        if refuse:
            print(f"REFUSED (SR-04): {refuse}")
            sys.exit(3)
    import stripe
    from core.db import db
    from core import provider_kyc as kyc
    from core import provider_payouts as payouts
    from core.stripe_client import stripe_client

    resolved = await kyc.resolve_account_target(db, {"id": args.account})
    if not resolved:
        print("No provider, trainer, practice or barn carries that Connected Account. Nothing done.")
        sys.exit(2)
    target, owner, _ = resolved
    client = stripe_client(os.environ.get("STRIPE_API_KEY"))
    try:
        listing = client.v1.payouts.list(params={"limit": max(1, min(args.limit, 100))},
                                         options={"stripe_account": args.account})
    except stripe.StripeError as exc:
        print(f"Stripe refused the payout read ({type(exc).__name__}). Check that the platform key holds Payouts read. Nothing recorded.")
        sys.exit(4)
    objects = payouts.payouts_from_listing(listing)
    print(f"account {_mask(args.account)}  owner {target['kind']} {_mask(owner.get('id'))}  payouts from Stripe: {len(objects)}")
    for obj in objects:
        arrival = obj.get("arrival_date")
        when = datetime.fromtimestamp(arrival, timezone.utc).date().isoformat() if arrival else "-"
        print(f"  {_mask(obj.get('id'))}  {obj.get('amount')} {obj.get('currency')}  {obj.get('status')}  arrives {when}")
    if not args.apply:
        print(f"Dry run: {len(objects)} payout(s) would be recorded. Re-run with --apply to write.")
        return
    recorded = await payouts.record_listed_payouts(db, args.account, objects)
    now = datetime.now(timezone.utc).isoformat()
    await db.audit_log.insert_one({
        "ts": now, "action": "admin.billing.payouts_backfilled", "actor_email": "(cli)", "actor_role": "(cli)",
        "resource_type": "stripe_connect_account", "resource_id": args.account, "outcome": "success",
        "metadata": {"owner_kind": target["kind"], "owner_id": owner.get("id"), "count": len(recorded),
                     "script": "scripts/backfill_connect_payouts.py"},
    })
    print(f"Applied {len(recorded)} payout(s) recorded.")


if __name__ == "__main__":
    asyncio.run(_main())
