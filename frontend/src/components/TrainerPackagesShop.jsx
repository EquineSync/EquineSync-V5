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

const money = (v) => `$${Number(v || 0).toFixed(2)}`;
const PURCHASE_TONE = { active: "success", pending: "warning", depleted: "neutral", refunded: "neutral", void: "neutral" };

export default function TrainerPackagesShop({ className = "" }) {
  const [packages, setPackages] = useState(null);
  const [purchases, setPurchases] = useState([]);
  const [riders, setRiders] = useState([]);
  const [riderId, setRiderId] = useState("");
  const [buying, setBuying] = useState(null);
  const [notice, setNotice] = useState(null);

  const load = useCallback(() => {
    api.get("/trainer-packages").then((r) => setPackages(r.data)).catch(() => setPackages([]));
    api.get("/trainer-package-purchases").then((r) => setPurchases(r.data)).catch(() => setPurchases([]));
    api.get("/riders").then((r) => setRiders(r.data || [])).catch(() => setRiders([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const buy = async (pkg) => {
    if (!riderId) { toast.error("Choose the rider this package is for"); return; }
    setBuying(pkg.id);
    setNotice(null);
    try {
      const { data } = await api.post(`/trainer-packages/${pkg.id}/purchase`, { rider_id: riderId });
      if (data?.url) {
        window.location.assign(data.url);
        return;
      }
      setNotice("Checkout could not be started. Nothing was charged.");
    } catch (err) {
      setNotice(err?.response?.data?.detail || "The purchase could not be started. Nothing was charged.");
    } finally {
      setBuying(null);
    }
  };

  if (packages && packages.length === 0 && purchases.length === 0) return null;

  return (
    <Card className={className} data-testid="trainer-packages-shop">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <div>
          <h2 className="font-display text-2xl">Lesson packages</h2>
          <p className="text-[12.5px] text-equine-platinum/60 mt-1">
            Buy a block of lesson credits from a trainer in your barn. One credit is used each time a lesson is completed for the rider.
          </p>
        </div>
        {riders.length > 0 && (
          <label className="text-[12px] text-equine-platinum/60">
            For rider
            <select value={riderId} onChange={(e) => setRiderId(e.target.value)} className="block mt-1 bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory text-[13px] min-h-[40px]" data-testid="trainer-package-rider">
              <option value="">Choose…</option>
              {riders.map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
            </select>
          </label>
        )}
      </div>

      {notice && (
        <div className="mb-4 rounded-lg border border-equine-amber/40 bg-equine-amber/10 px-3 py-2.5 text-[12.5px] text-equine-platinum/85" role="status" data-testid="trainer-package-notice">
          {notice}
        </div>
      )}

      {packages && packages.length > 0 && (
        <div className="space-y-2" data-testid="trainer-packages-available">
          {packages.map((p) => (
            <div key={p.id} className="py-3 hairline flex items-start justify-between gap-3" data-testid={`shop-package-${p.id}`}>
              <div>
                <div className="text-equine-ivory text-[15px]">{p.name}</div>
                <div className="text-[12px] text-equine-platinum/55 mt-0.5">{p.trainer_name || "Trainer"} · {p.lesson_credits} lesson credit{p.lesson_credits === 1 ? "" : "s"}</div>
                {p.description && <div className="text-[12.5px] text-equine-platinum/65 mt-1">{p.description}</div>}
              </div>
              <div className="text-right shrink-0">
                <div className="font-display text-xl text-equine-ivory mb-1">{money(p.price)}</div>
                <button type="button" disabled={buying === p.id || riders.length === 0} onClick={() => buy(p)} className="btn-primary text-[12px] !py-2 !px-3 inline-flex items-center gap-1.5 disabled:opacity-40" data-testid={`shop-package-buy-${p.id}`} title={riders.length === 0 ? "No rider on record to buy for" : ""}>
                  <ShoppingBag className="w-3.5 h-3.5" /> {buying === p.id ? "Opening checkout…" : "Buy"}
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {purchases.length > 0 && (
        <div className="mt-6" data-testid="trainer-package-purchases">
          <div className="label-eyebrow mb-2">Your purchases</div>
          <div className="space-y-2">
            {purchases.map((s) => (
              <div key={s.id} className="py-2 hairline flex items-center justify-between gap-3 text-[13px]" data-testid={`shop-purchase-${s.id}`}>
                <div className="text-equine-silver/85">{s.package_name} <span className="text-equine-platinum/55">· {money(s.price)}</span></div>
                <div className="flex items-center gap-2">
                  <span className="text-equine-platinum/65">{s.lesson_credits_remaining ?? 0}/{s.lesson_credits_total ?? 0} credits left</span>
                  <StatusPill tone={PURCHASE_TONE[s.status] || "neutral"}>{s.status}</StatusPill>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </Card>
  );
}
