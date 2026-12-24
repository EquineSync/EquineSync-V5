/**
 * TrainerPackagesShop — the owner's side of lesson packages (G1 close-out A6).
 * Browse the active packages trainers in this barn offer, buy one for a
 * rider, and see purchases with the credits remaining. Buying opens Stripe
 * Checkout from the API; the API refuses before any checkout exists when a
 * guardian's consent is required for the rider, when the trainer's payout
 * onboarding is incomplete, or while the live-money flag for this surface
 * is off, and each refusal is shown as returned.
 */
import React, { useCallback, useEffect, useState } from "react";
import { ShoppingBag } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { describeTerms, purchaseExpiry } from "../lib/packageExpiry";
import { CreditWalletList, useCreditWallets } from "./AccountCreditWallets";
import PackageCreditHistory from "./PackageCreditHistory";

export const LESSON_PACKAGE_DESCRIPTION =
  "Buy a block of lesson credits from a trainer in your barn. " +
  "When a package covers a lesson, one credit is used when that rider’s lesson with the trainer is completed. " +
  "A rider's credits are shared: any of them can be used for the rider's lessons with that trainer, whoever bought them.";

const money = (v) => `$${Number(v || 0).toFixed(2)}`;
const PURCHASE_TONE = { active: "success", pending: "warning", depleted: "neutral", refunded: "neutral", void: "neutral" };

const expiry = (purchase) => purchaseExpiry(purchase, undefined, purchase.barn_timezone); // it is a cutoff against lesson times, so it reads on the barn's clock

export default function TrainerPackagesShop({ className = "", showDescription = true }) {
  const [packages, setPackages] = useState(null);
  const [purchases, setPurchases] = useState([]);
  const [riders, setRiders] = useState([]);
  const [riderId, setRiderId] = useState("");
  const [buying, setBuying] = useState(null);
  const [notice, setNotice] = useState(null);
  // FD-2026-09-27-37 clause 7.1: the payment rail is chosen here, before the
  // Checkout Session exists. Card is always offered; bank transfer (2% off,
  // credits on settlement) only when the API lists it.
  const [rails, setRails] = useState([{ rail: "card", label: "Card", discount_bps: 0 }]);
  const [choosing, setChoosing] = useState(null);
  const [rail, setRail] = useState("card");
  // FF-14-R006: account credit held with trainers (only while the API offers it).
  const wallets = useCreditWallets("/trainer-credit-wallets");

  const load = useCallback(() => {
    // A failed reload keeps what was last loaded, so a refusal shown with it stays on screen and Buy can be
    // tried again (CodeRabbit, 16 Nov). The first load still falls back to empty lists.
    api.get("/trainer-packages").then((r) => setPackages(r.data)).catch(() => setPackages((current) => current ?? []));
    api.get("/trainer-package-purchases").then((r) => setPurchases(r.data)).catch(() => {});
    // F-25-6: the riders this account may buy for (its own, a guardian's
    // child, an adult rider the barn linked to it; barn management, anyone).
    api.get("/trainer-packages/buyable-riders").then((r) => setRiders(Array.isArray(r.data) ? r.data : [])).catch(() => {});
    api.get("/trainer-packages/payment-options").then((r) => { if (r.data?.rails?.length) setRails(r.data.rails); }).catch(() => {});
  }, []);
  useEffect(() => { load(); }, [load]);

  const bankTransfer = rails.find((r) => r.rail === "bank_transfer");

  const startBuy = (pkg) => {
    if (!riderId) { toast.error("Choose the rider this package is for"); return; }
    if (!bankTransfer) { buy(pkg, "card"); return; }
    setRail("card");
    setChoosing((cur) => (cur === pkg.id ? null : pkg.id));
  };

  const buy = async (pkg, chosenRail) => {
    if (!riderId) { toast.error("Choose the rider this package is for"); return; }
    setBuying(pkg.id);
    setNotice(null);
    try {
      // FF-14-R006: the expiry terms this card showed go with the purchase; the API refuses expiring terms not shown.
      const { data } = await api.post(`/trainer-packages/${pkg.id}/purchase`, { rider_id: riderId, payment_rail: chosenRail || "card", credit_expiry_seen: pkg.credit_expiry ?? null });
      if (data?.url) {
        window.location.assign(data.url);
        return;
      }
      setNotice("Checkout could not be started. Nothing was charged.");
    } catch (err) {
      setNotice(err?.response?.data?.detail || "The purchase could not be started. Nothing was charged.");
      if (err?.response?.status === 409) load();  // e.g. the package's terms changed: show them as they are now
    } finally {
      setBuying(null);
    }
  };

  if (packages && packages.length === 0 && purchases.length === 0) return null;

  return (
    <Card className={className} data-testid="trainer-packages-shop">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <div>
          <h2 className="font-display text-2xl">Lesson Packages</h2>
          {showDescription && (
            <p className="text-sm text-equine-inkMuted mt-1">{LESSON_PACKAGE_DESCRIPTION}</p>
          )}
        </div>
        {riders.length > 0 && (
          <label className="text-sm text-equine-inkMuted">
            For rider
            <select value={riderId} onChange={(e) => setRiderId(e.target.value)} className="block mt-1 bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory text-sm min-h-[40px]" data-testid="trainer-package-rider">
              <option value="">Choose…</option>
              {riders.map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
            </select>
          </label>
        )}
      </div>

      {riders.length === 0 && (
        <div className="mb-4 text-sm text-equine-inkMuted" data-testid="trainer-package-no-riders">
          No rider is linked to your account yet. Ask the barn to link you to your rider, or to your child through a guardian link, and they will appear here.
        </div>
      )}

      {notice && (
        <div className="mb-4 rounded-lg border border-equine-amber/40 bg-equine-amber/10 px-3 py-2.5 text-sm text-equine-inkMuted" role="status" data-testid="trainer-package-notice">
          {notice}
        </div>
      )}

      {packages && packages.length > 0 && (
        <div className="space-y-2" data-testid="trainer-packages-available">
          {packages.map((p) => (
            <div key={p.id} className="py-3 hairline flex flex-wrap items-start justify-between gap-3" data-testid={`shop-package-${p.id}`}>
              <div>
                <div className="text-equine-ivory text-[15px]">{p.name}</div>
                <div className="text-sm text-equine-inkMuted mt-0.5">{p.trainer_name || "Trainer"} · {p.lesson_credits} lesson credit{p.lesson_credits === 1 ? "" : "s"}</div>
                {p.description && <div className="text-sm text-equine-inkMuted mt-1">{p.description}</div>}
                {describeTerms(p.credit_expiry) && <div className="text-sm text-equine-inkMuted mt-1" data-testid={`shop-package-terms-${p.id}`}>{describeTerms(p.credit_expiry)}</div>}
              </div>
              <div className="text-right shrink-0">
                <div className="font-display text-xl text-equine-ivory mb-1">{money(p.price)}</div>
                <button type="button" disabled={buying === p.id || riders.length === 0} onClick={() => startBuy(p)} className="btn-primary text-sm !py-2 !px-3 inline-flex items-center gap-1.5 disabled:opacity-40" data-testid={`shop-package-buy-${p.id}`} title={riders.length === 0 ? "No rider on record to buy for" : ""}>
                  <ShoppingBag className="w-3.5 h-3.5" /> {buying === p.id ? "Opening checkout…" : "Buy"}
                </button>
              </div>
              {choosing === p.id && bankTransfer && (
                <RailChooser pkg={p} bankTransfer={bankTransfer} rail={rail} setRail={setRail} busy={buying === p.id} onConfirm={() => buy(p, rail)} />
              )}
            </div>
          ))}
        </div>
      )}

      {purchases.length > 0 && (
        <div className="mt-6" data-testid="trainer-package-purchases">
          <div className="label-eyebrow mb-2">Your Purchases</div>
          <div className="space-y-2">
            {purchases.map((s) => (
              <div key={s.id} className="py-2 hairline flex flex-wrap items-center justify-between gap-3 text-sm" data-testid={`shop-purchase-${s.id}`}>
                <div className="text-equine-ink">{s.package_name} <span className="text-equine-inkMuted">· {money(s.price)}</span>
                  {expiry(s) && <div className={`text-sm mt-0.5 ${expiry(s).expired ? "text-equine-clay" : "text-equine-inkMuted"}`} data-testid={`shop-purchase-expiry-${s.id}`}>{expiry(s).text}</div>}
                </div>
                <div className="flex items-center gap-2">
                  <span className="text-equine-inkMuted">{s.lesson_credits_remaining ?? 0}/{s.lesson_credits_total ?? 0} credits left</span>
                  <StatusPill tone={PURCHASE_TONE[s.status] || "neutral"}>{purchaseLabel(s)}</StatusPill>
                </div>
                <PackageCreditHistory purchase={s} className="basis-full" testId={`shop-purchase-history-${s.id}`} />
              </div>
            ))}
          </div>
        </div>
      )}
      <CreditWalletList title="Your Trainer Credit" wallets={wallets.wallets} nameKey="trainer_name" fallbackName="Trainer" testId="shop-credit-wallets" />
    </Card>
  );
}

export function purchaseLabel(s) {
  if (s.status === "pending" && s.payment_rail === "bank_transfer") return "awaiting bank transfer";
  // #1775: a bank account that failed microdeposit verification was never debited, so nothing was returned.
  if (s.status === "failed" && s.settlement_status === "verification_failed") return "bank account not verified";
  if (s.status === "failed") return "payment returned";
  return s.status;
}

function RailChooser({ pkg, bankTransfer, rail, setRail, busy, onConfirm }) {
  const priceCents = pkg.package_price_cents ?? Math.round(Number(pkg.price || 0) * 100);
  // The API derives the discount (2% of the price, zero when the $2.00 minimum
  // fee binds); the local formula is only a fallback for rows without it.
  const discount = pkg.ach_discount_cents ?? Math.floor((priceCents * (bankTransfer.discount_bps || 0)) / 10000);
  const cents = (c) => `$${(c / 100).toFixed(2)}`;
  const option = (value, label, amount, note, testId) => (
    <label className={`flex items-start gap-3 rounded-lg border px-3 py-2.5 cursor-pointer ${rail === value ? "border-equine-lilac bg-equine-lilac/10" : "border-equine-graphite/60"}`} data-testid={testId}>
      <input type="radio" name={`rail-${pkg.id}`} value={value} checked={rail === value} onChange={() => setRail(value)} className="mt-1" />
      <span className="flex-1 min-w-0">
        <span className="flex items-center justify-between gap-3 text-[15px] text-equine-ivory">
          <span>{label}</span><span className="font-display">{cents(amount)}</span>
        </span>
        {note && <span className="block text-sm text-equine-inkMuted mt-0.5">{note}</span>}
      </span>
    </label>
  );
  return (
    <div className="basis-full mt-3 space-y-2" data-testid={`shop-rail-chooser-${pkg.id}`}>
      <div className="text-sm text-equine-inkMuted">How would you like to pay?</div>
      {option("card", "Card", priceCents, "Lesson credits are available right away.", `shop-rail-card-${pkg.id}`)}
      {option(
        "bank_transfer",
        discount > 0 ? `Bank transfer — save ${cents(discount)}` : "Bank transfer — same price",
        priceCents - discount,
        `Lesson credits become available once the transfer settles, usually within ${bankTransfer.settlement_business_days || 4} business days. A returned transfer carries a ${cents(bankTransfer.returned_payment_fee_cents || 2500)} returned-payment fee.`,
        `shop-rail-bank-${pkg.id}`,
      )}
      <button type="button" disabled={busy} onClick={onConfirm} className="btn-primary text-sm !py-2 !px-3 inline-flex items-center gap-1.5 disabled:opacity-40" data-testid={`shop-rail-continue-${pkg.id}`}>
        {busy ? "Opening checkout…" : "Continue to payment"}
      </button>
    </div>
  );
}
