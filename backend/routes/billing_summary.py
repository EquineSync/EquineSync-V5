"""Read-only personal dashboard projection; no view, send or payment effects.

QR-003 / BIL-R035, R062, R068. This deliberately uses the current payer
authority, not the staff invoice list. Designated non-owner payer capability
must be implemented separately before it is enabled here.
"""
from datetime import date, datetime, timezone
from collections import Counter
from fastapi import APIRouter, Depends, HTTPException

from core import invoice_aging, billing_access, billing_responsibility as br, platform_service_fee as psf
from core.billing_projection import MAX_CENTS, enrich_invoices, project_invoice, project_rows
from core.tenancy import barn_filter, find_barn_doc, resolve_barn_id


def reconciliation_reason(row):
    """Compatibility helper; use the same financial truth as collection."""
    return project_invoice(row)["collection_hold"]


def summarize_invoices(rows, *, barn_id, as_of=None):
    """Aggregate all authorized invoices using the shared collection projection.

    Any unresolved row withholds the aggregate. Provider/package surfaces
    remain separate; account credits are never silently netted into bills.
    """
    groups = {}
    review_needed = False
    visible_count = 0
    reconciliation = []
    # The endpoint supplies projections enriched with linked credit evidence.
    # Pure callers get the same deterministic row projection.
    projected = project_rows(rows)
    identities = Counter((row.get('barn_id', 'primary'), row['id']) for row in rows if row.get('id'))
    for row, computed in zip(rows, projected):
        p = row.get("financial_projection") or computed["financial_projection"]
        if row.get('id') and identities[(row.get('barn_id', 'primary'), row['id'])] > 1:
            p = computed['financial_projection']
        if row.get("status") == "draft":
            continue
        visible_count += 1
        if p["collection_hold"]:
            review_needed = True
            reconciliation.append({"invoice_id": row.get("id"), "reason": p["collection_hold"],
                                   "state": p["state"], "action_owner": "invoice_issuer",
                                   "next_action": "Ask the issuer to reconcile this bill before another payment."})
            continue
        if p["state"] != "payable":
            continue
        cents = p["remaining_service_amount_cents"]
        raw_day = row["due_date"]
        issuer = p["issuer_id"] if p["issuer_kind"] in {"trainer", "trainer_program"} else None
        group = groups.setdefault((p["issuer_kind"], p["issuer_id"], p["currency"]), {
            "issuer_id": issuer, "issuer_kind": p["issuer_kind"],
            "currency": p["currency"], "invoice_count": 0, "amount_due_cents": 0,
            "service_amount_cents": 0, "platform_fee_cents": 0,
            "overdue_cents": 0, "next_due_date": None, "aging_status": "ready", "aging_review_count": 0, "aging_bases": [],
            "disputed_in_time_invoice_count": 0, "disputed_in_time_cents": 0,
        })
        quote = p["quote"]
        group["invoice_count"] += 1
        group["service_amount_cents"] += cents
        group["platform_fee_cents"] += quote["platform_service_fee_cents"]
        group["amount_due_cents"] += quote["buyer_price_cents"]
        aging = invoice_aging.for_report(row.get("aging_projection"), as_of)
        basis = invoice_aging.aging_bases([{"aging_projection": aging}])[0]
        if basis not in group["aging_bases"]:
            group["aging_bases"].append(basis)
        if aging.get("state") not in {"current", "due", "past_due"}:
            group["aging_status"] = "unavailable"
            group["aging_review_count"] += 1
        else:
            # FF-34-R005 C2: an open dispute's share is not overdue; the undisputed share of the
            # fee-inclusive price is (BPF-REQ-053).
            disputed = p.get("disputed_amount_cents") if type(p.get("disputed_amount_cents")) is int else 0
            undisputed = max(0, cents - disputed)
            undisputed_price = quote["buyer_price_cents"] if undisputed == cents else (
                quote["buyer_price_cents"] * undisputed // cents if cents else 0)
            if p.get("in_dispute") is True and p.get("dispute_before_due") is True and undisputed < cents:
                # Founder, 11 Nov: the disputed part of a dispute raised on or before the due date has its own count,
                # never grouped with overdue; the undisputed rest still ages. The two parts add up to the price.
                group["disputed_in_time_invoice_count"] += 1
                group["disputed_in_time_cents"] += quote["buyer_price_cents"] - undisputed_price
            if aging["state"] == "past_due":
                group["overdue_cents"] += undisputed_price
        if group["next_due_date"] is None or raw_day < group["next_due_date"]:
            group["next_due_date"] = raw_day
    for group in groups.values():
        if any(value > MAX_CENTS for key, value in group.items() if key.endswith("_cents")):
            review_needed = True
            reconciliation.append({
                "invoice_id": None, "issuer_kind": group["issuer_kind"], "issuer_id": group["issuer_id"],
                "reason": "The combined invoice balance exceeds the supported exact amount and needs issuer reconciliation.",
                "state": "review_required", "action_owner": "invoice_issuer",
                "next_action": "Review individual bills with the issuer; a combined exact balance is unavailable.",
            })
    for group in groups.values():
        if group["aging_review_count"]:
            group["overdue_cents"] = None
    return {
        "barn_id": barn_id, "as_of_date": as_of.isoformat() if as_of else None,
        "aging_bases": invoice_aging.aging_bases(rows),
        "status": "review_required" if review_needed else "ready",
        "has_invoices": visible_count > 0,
        # Withhold an incomplete aggregate rather than imply a partial sum
        # is the full balance. The Billing link remains available.
        "groups": [] if review_needed else list(groups.values()),
        "pricing_version": psf.PRICING_VERSION,
        "reconciliation": reconciliation,
        "balance_scope": "facility_and_training_invoices_only",
    }


def build_router(*, db, get_current_user):
    router = APIRouter()

    @router.get("/billing/my-summary")
    async def my_summary(as_of_date: date = None, user=Depends(get_current_user)):
        if not (await br.capabilities(db, user))["my_bills"]:
            raise HTTPException(403, billing_access.REFUSAL)
        # Current aging uses one server instant in each issuer timezone. An
        # explicit report day is labeled separately and never changes status.
        now = datetime.now(timezone.utc)
        rows = await enrich_invoices(db, await br.personal_invoices(db, user), now=now, report_day=as_of_date)
        from core.billing_age import eligible
        if await eligible(db, user):
            from core.trainer_invoice_operations import list_invoices
            # The trainer owner already computed financial truth before
            # removing its private ledger/source fields from payer rows.
            # Reprojecting that minimized row invents a missing-ledger hold.
            trainer_rows = [row for row in await list_invoices(db, user) if row.get('owner_id') == user['id']]
            rows += await invoice_aging.enrich(db, trainer_rows, now=now, report_day=as_of_date)
        result = summarize_invoices(rows, barn_id=resolve_barn_id(user), as_of=as_of_date)
        result["as_of_instant"] = now.isoformat()
        barn = await find_barn_doc(db, result["barn_id"], {"_id": 0, "name": 1}) or {}
        result["facility_name"] = barn.get("name") or "Current facility"
        for group in result["groups"]:
            issuer = await db.users.find_one(barn_filter(user, {"id": group["issuer_id"]}),
                                           {"_id": 0, "full_name": 1}) if group["issuer_id"] else None
            if group["issuer_kind"] == "trainer_program":
                program = await db.trainer_billing_programs.find_one(barn_filter(user, {'id': group['issuer_id']}), {'_id':0,'name':1})
                issuer = {'full_name': (program or {}).get('name')}
            group["issuer_name"] = (issuer or {}).get("full_name") or ("Training program" if group["issuer_id"] else result["facility_name"])
        return result

    return router
