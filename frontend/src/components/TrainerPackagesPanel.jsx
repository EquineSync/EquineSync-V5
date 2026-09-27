/**
 * TrainerPackagesPanel — the trainer's side of lesson packages (G1 close-out
 * A6; PR #26 built the API with no front end). A trainer publishes package
 * offerings (name, price, lesson credits), sees them listed, and sees the
 * purchases clients have made with the credits remaining. Checkout, credit
 * decrement on lesson completion and refunds stay on the API; nothing here
 * moves money. Payouts need the trainer's Connect onboarding, which the
 * trainer dashboard's status panel drives.
 */
import React, { useCallback, useEffect, useState } from "react";
import { Package, Plus } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { MIN_TRAINER_PROCEEDS_CENTS, centsToMoney, dollarsToCents, packagePricing } from "../lib/trainerPackagePricing";
import { purchaseLabel } from "./TrainerPackagesShop";

const money = (v) => `$${Number(v || 0).toFixed(2)}`;
const PURCHASE_TONE = { active: "success", pending: "warning", depleted: "neutral", refunded: "neutral", void: "neutral" };

export default function TrainerPackagesPanel({ className = "" }) {
  const [packages, setPackages] = useState(null);
  const [purchases, setPurchases] = useState([]);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  // FD-2026-09-27-37: the trainer types what they receive; the buyer-facing
  // Package Price (proceeds plus the 7% platform service fee) is shown as
  // they type, so nothing is a surprise after the first sale.
  const [form, setForm] = useState({ name: "", description: "", proceeds: "", lesson_credits: "" });
  const proceedsCents = dollarsToCents(form.proceeds);
  const preview = packagePricing(proceedsCents);

  const load = useCallback(() => {
    api.get("/trainer/packages").then((r) => setPackages(r.data)).catch(() => setPackages([]));
    api.get("/trainer/package-purchases").then((r) => setPurchases(r.data)).catch(() => setPurchases([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const submit = async (e) => {
    e.preventDefault();
    const credits = Number(form.lesson_credits);
    if (!form.name.trim() || !(proceedsCents > 0) || !(credits > 0)) {
      toast.error("Name, the amount you receive, and at least one lesson credit are required");
      return;
    }
    if (proceedsCents < MIN_TRAINER_PROCEEDS_CENTS) {
      toast.error(`The minimum you can receive for a package is ${centsToMoney(MIN_TRAINER_PROCEEDS_CENTS)}`);
      return;
    }
    setSaving(true);
    try {
      await api.post("/trainer/packages", {
        name: form.name.trim(),
        description: form.description.trim() || null,
        trainer_proceeds_cents: proceedsCents,
        lesson_credits: Math.floor(credits),
      });
      toast.success("Package published");
      setForm({ name: "", description: "", proceeds: "", lesson_credits: "" });
      setOpen(false);
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not publish the package");
    } finally {
      setSaving(false);
    }
  };

  const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";

  return (
    <Card className={className} data-testid="trainer-packages-panel">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <div>
          <h2 className="font-display text-2xl">Lesson packages</h2>
          <p className="text-[12.5px] text-equine-platinum/60 mt-1">
            Clients buy a block of lesson credits; one credit comes off each time you complete a lesson for that rider.
          </p>
        </div>
        <button type="button" onClick={() => setOpen((v) => !v)} className="btn-secondary inline-flex items-center gap-2" data-testid="trainer-package-new">
          <Plus className="w-4 h-4" /> {open ? "Close" : "New package"}
        </button>
      </div>

      {open && (
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-5" data-testid="trainer-package-form">
          <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Package name" className={`${input} md:col-span-2`} data-testid="trainer-package-name" />
          <input type="number" min="10" step="0.01" value={form.proceeds} onChange={(e) => setForm({ ...form, proceeds: e.target.value })} placeholder="You receive (USD)" aria-label="You receive (USD)" className={input} data-testid="trainer-package-proceeds" />
          <input type="number" min="1" step="1" value={form.lesson_credits} onChange={(e) => setForm({ ...form, lesson_credits: e.target.value })} placeholder="Lesson credits" className={input} data-testid="trainer-package-credits" />
          <textarea value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} placeholder="What the package includes (optional)" rows={2} className={`${input} md:col-span-4`} data-testid="trainer-package-description" />
          <dl className="md:col-span-4 grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-[13px] rounded-lg border border-equine-graphite/50 px-3 py-2.5" data-testid="trainer-package-pricing-preview">
            <dt className="text-equine-platinum/65">You receive</dt>
            <dd className="text-equine-ivory text-right" data-testid="trainer-package-preview-proceeds">{centsToMoney(preview.trainer_proceeds_cents)}</dd>
            <dt className="text-equine-platinum/65">Platform service fee (7%)</dt>
            <dd className="text-equine-ivory text-right" data-testid="trainer-package-preview-fee">{centsToMoney(preview.platform_service_fee_cents)}</dd>
            <dt className="text-equine-platinum/85">Buyers see</dt>
            <dd className="text-equine-ivory text-right font-display text-[15px]" data-testid="trainer-package-preview-price">{centsToMoney(preview.package_price_cents)}</dd>
            <dd className="col-span-2 text-[12px] text-equine-platinum/55">The price buyers see includes the platform service fee. You receive the full amount you enter; minimum {centsToMoney(MIN_TRAINER_PROCEEDS_CENTS)}.</dd>
          </dl>
          <div className="md:col-span-4">
            <button type="submit" disabled={saving} className="btn-primary inline-flex items-center gap-2" data-testid="trainer-package-submit">
              <Package className="w-4 h-4" /> {saving ? "Publishing…" : "Publish package"}
            </button>
          </div>
        </form>
      )}

      {packages === null && <div className="text-[13px] text-equine-platinum/60">Loading…</div>}
      {packages && packages.length === 0 && (
        <div className="text-[13px] text-equine-platinum/60" data-testid="trainer-packages-empty">No packages yet. Publish one to let your clients buy lesson credits.</div>
      )}
      {packages && packages.length > 0 && (
        <div className="space-y-2" data-testid="trainer-packages-list">
          {packages.map((p) => (
            <div key={p.id} className="py-3 hairline flex items-start justify-between gap-3" data-testid={`trainer-package-${p.id}`}>
              <div>
                <div className="text-equine-ivory text-[15px]">{p.name}</div>
                {p.description && <div className="text-[12.5px] text-equine-platinum/65 mt-0.5">{p.description}</div>}
                <div className="text-[12px] text-equine-platinum/55 mt-1">{p.lesson_credits} lesson credit{p.lesson_credits === 1 ? "" : "s"}</div>
              </div>
              <div className="text-right shrink-0">
                <div className="font-display text-xl text-equine-ivory" data-testid={`trainer-package-price-${p.id}`}>{money(p.price)}</div>
                {p.trainer_proceeds_cents != null && (
                  <div className="text-[12px] text-equine-platinum/55" data-testid={`trainer-package-proceeds-${p.id}`}>you receive {centsToMoney(p.trainer_proceeds_cents)}</div>
                )}
                <StatusPill tone={p.active ? "success" : "neutral"}>{p.active ? "on sale" : "inactive"}</StatusPill>
              </div>
            </div>
          ))}
        </div>
      )}

      {purchases.length > 0 && (
        <div className="mt-6" data-testid="trainer-package-sales">
          <div className="label-eyebrow mb-2">Purchases</div>
          <div className="space-y-2">
            {purchases.map((s) => (
              <div key={s.id} className="py-2 hairline flex items-center justify-between gap-3 text-[13px]" data-testid={`trainer-package-sale-${s.id}`}>
                <div className="text-equine-silver/85">{s.package_name} <span className="text-equine-platinum/55">· {money(s.price)}</span></div>
                <div className="flex items-center gap-2">
                  <span className="text-equine-platinum/65">{s.lesson_credits_remaining ?? 0}/{s.lesson_credits_total ?? 0} credits left</span>
                  <StatusPill tone={PURCHASE_TONE[s.status] || "neutral"}>{purchaseLabel(s)}</StatusPill>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </Card>
  );
}
