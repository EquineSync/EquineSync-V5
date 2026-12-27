/**
 * TrainerPackagePurchase — the return page Stripe Checkout sends a buyer to
 * after a lesson-package purchase (success_url / cancel_url in
 * routes/trainer_billing_packages.py). Reads the buyer's own purchases and
 * shows this one. "pending" after `?paid=1` means the webhook has not
 * landed yet; the page re-reads a few times before saying so.
 */
import React, { useCallback, useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { CheckCircle2, ArrowRight, RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import PackageCreditHistory from "../components/PackageCreditHistory";

const PURCHASE_TONE = { active: "success", pending: "warning", depleted: "neutral", refunded: "neutral", void: "neutral", failed: "critical" };
const money = (v) => `$${Number(v || 0).toFixed(2)}`;

// F-26-6 (Directive 26, 29 Sep 2026): the headline follows the purchase's own
// state, never the `?paid=1` query string alone. A buyer reopening a completed
// purchase from history or a notification link was told it "was not completed".
export function headline(row, paid) {
  if (row === undefined) return "Loading your purchase…";
  if (row === null) return "We could not find this purchase.";
  if (row.status === "active" || row.status === "depleted") return "Paid — your lesson credits are ready.";
  if (row.status === "refunded") return "This purchase was refunded.";
  // #1775: a bank account that failed microdeposit verification was never debited, so nothing was returned.
  if (row.status === "failed" && row.settlement_status === "verification_failed") return "Your bank account could not be verified; this purchase is cancelled.";
  if (row.status === "failed") return "Your bank transfer was returned; this purchase is cancelled.";
  if (row.payment_rail === "bank_transfer" && row.settlement_status === "processing") return "Thanks — your bank transfer is processing.";
  if (paid) return "Thanks — your payment is being confirmed.";
  return "This purchase was not completed.";
}

export default function TrainerPackagePurchase() {
  const { purchaseId } = useParams();
  const [params] = useSearchParams();
  const paid = params.get("paid") === "1";
  const [row, setRow] = useState(undefined);
  const [tries, setTries] = useState(0);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get("/trainer-package-purchases");
      setRow((data || []).find((p) => p.id === purchaseId) || null);
    } catch {
      setRow(null);
    }
  }, [purchaseId]);

  useEffect(() => { load(); }, [load, tries]);
  useEffect(() => {
    // A bank transfer stays pending for days by design (terms 3.2); only a card
    // payment is worth re-reading for the webhook to land.
    if (!paid || !row || row.status !== "pending" || row.payment_rail === "bank_transfer" || tries >= 5) return undefined;
    const t = setTimeout(() => setTries((n) => n + 1), 2000);
    return () => clearTimeout(t);
  }, [paid, row, tries]);

  return (
    <div data-testid="trainer-package-purchase-page">
      <PageHeader eyebrow="Billing" title="Lesson Package" subtitle={headline(row, paid)} />
      <Card>
        {row === undefined && <div className="text-sm text-equine-inkMuted">Loading…</div>}
        {row === null && <div className="text-sm text-equine-inkMuted" data-testid="trainer-package-purchase-missing">We could not find this purchase on your account.</div>}
        {row && (
          <div data-testid={`trainer-package-purchase-${row.id}`}>
            <div className="flex items-center gap-3 mb-3">
              {row.status === "active" ? <CheckCircle2 className="w-6 h-6 text-equine-sage" /> : <RefreshCw className="w-6 h-6 text-equine-inkMuted" />}
              <div>
                <div className="text-equine-ivory text-[16px]">{row.package_name}</div>
                <div className="text-sm text-equine-inkMuted">{money(row.price)} · {row.lesson_credits_total} lesson credits</div>
              </div>
              <StatusPill tone={PURCHASE_TONE[row.status] || "neutral"}>{row.status}</StatusPill>
            </div>
            {row.trainer_proceeds_cents != null && (
              // Terms section 6 (FD-2026-09-27-37): the receipt itemises what the
              // buyer paid, the trainer's share and the platform service fee, so a
              // refund conversation has the retained amount in dollars to point at.
              <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-0.5 text-sm mb-3 rounded-lg border border-equine-graphite/50 px-3 py-2" data-testid="trainer-package-receipt">
                <dt className="text-equine-inkMuted">{row.package_name} — {row.lesson_credits_total} lesson credit{row.lesson_credits_total === 1 ? "" : "s"}</dt>
                <dd className="text-equine-ivory text-right">{`$${(row.package_price_cents / 100).toFixed(2)}`}</dd>
                {row.discount_cents > 0 && (
                  <>
                    <dt className="text-equine-inkMuted pl-3">Bank transfer discount</dt>
                    <dd className="text-equine-inkMuted text-right">{`−$${(row.discount_cents / 100).toFixed(2)}`}</dd>
                    <dt className="text-equine-inkMuted">You pay</dt>
                    <dd className="text-equine-ivory text-right">{`$${((row.amount_cents ?? row.package_price_cents - row.discount_cents) / 100).toFixed(2)}`}</dd>
                  </>
                )}
                <dt className="text-equine-inkMuted pl-3">Trainer receives</dt>
                <dd className="text-equine-inkMuted text-right">{`$${(row.trainer_proceeds_cents / 100).toFixed(2)}`}</dd>
                <dt className="text-equine-inkMuted pl-3">EquineSync platform service fee</dt>
                <dd className="text-equine-inkMuted text-right">{`$${(row.platform_service_fee_cents / 100).toFixed(2)}`}</dd>
              </dl>
            )}
            {row.last_refund_disclosure && (
              <div className="text-sm text-equine-inkMuted mb-3 rounded-lg border border-equine-graphite/50 px-3 py-2" data-testid="trainer-package-purchase-refund">
                {row.last_refund_disclosure}
              </div>
            )}
            {row.status === "pending" && row.payment_rail === "bank_transfer" && (
              <div className="text-sm text-equine-inkMuted" data-testid="trainer-package-purchase-awaiting-settlement">
                Your bank transfer is processing. Lesson credits become available once it settles, usually within 4 business days; you will see them here and your trainer will be told. Nothing further is needed from you.
              </div>
            )}
            {row.status === "failed" && row.settlement_status === "verification_failed" && (
              <div className="text-sm text-equine-inkMuted" data-testid="trainer-package-purchase-failed">
                Your bank account could not be verified, so no payment was taken and no lesson credits were issued. No fee applies. You can buy the package again with a card or another bank account.
              </div>
            )}
            {row.status === "failed" && row.settlement_status !== "verification_failed" && (
              <div className="text-sm text-equine-inkMuted" data-testid="trainer-package-purchase-failed">
                Your bank transfer was returned unpaid. No lesson credits were issued and this purchase is cancelled. A ${((row.returned_payment_fee_due_cents ?? 2500) / 100).toFixed(2)} returned-payment fee applies. You can buy the package again by card.
              </div>
            )}
            {row.status === "pending" && row.payment_rail !== "bank_transfer" && paid && (
              <div className="text-sm text-equine-inkMuted" data-testid="trainer-package-purchase-pending">
                {tries < 5 ? "Waiting for the payment confirmation…" : "The payment is still being confirmed. Your credits appear here as soon as it lands; nothing further is needed from you."}
              </div>
            )}
            {row.status === "pending" && !paid && (
              <div className="text-sm text-equine-inkMuted">No charge was made. You can buy again from the Owner Portal.</div>
            )}
            {row.status === "active" && (
              <div className="text-sm text-equine-inkMuted">{row.lesson_credits_remaining} credit{row.lesson_credits_remaining === 1 ? "" : "s"} ready to use.</div>
            )}
            <PackageCreditHistory purchase={row} testId="trainer-package-purchase-history" />
          </div>
        )}
        <div className="mt-5">
          <Link to="/owner-portal" className="btn-secondary inline-flex items-center gap-2" data-testid="trainer-package-purchase-back">
            Back to the Owner Portal <ArrowRight className="w-4 h-4" />
          </Link>
        </div>
      </Card>
    </div>
  );
}
