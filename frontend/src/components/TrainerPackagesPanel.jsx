/**
 * TrainerPackagesPanel — the trainer's side of lesson packages (G1 close-out
 * A6; PR #26 built the API with no front end). A trainer publishes package
 * offerings (name, price, lesson credits), sees them listed, and sees the
 * purchases clients have made with the credits remaining. Checkout, credit
 * decrement on lesson completion and refunds stay on the API; nothing here
 * moves money. Payouts need the trainer's Connect onboarding, which the
 * trainer dashboard's status panel drives.
 */
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { Package, Plus, Undo2 } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "./FinanceRecovery";
import { Card, StatusPill } from "./Primitives";
import { MIN_TRAINER_PROCEEDS_CENTS, centsToMoney, dollarsToCents, packagePricing } from "../lib/trainerPackagePricing";
import { purchaseLabel } from "./TrainerPackagesShop";
import { describeTerms, expiryToSend, purchaseExpiry } from "../lib/packageExpiry";
import { RefundDueSheet, refundDue } from "./TrainerRefundDue";
import { CreditWalletList, useCreditWallets } from "./AccountCreditWallets";
import PackageCreditHistory from "./PackageCreditHistory";
import RemoveCreditsSheet from "./RemoveCreditsSheet";

const money = (v) => `$${Number(v || 0).toFixed(2)}`;
const PURCHASE_TONE = { active: "success", pending: "warning", depleted: "neutral", refunded: "neutral", void: "neutral" };

export default function TrainerPackagesPanel({ className = "", purchaseRefreshVersion = 0 }) {
  const [packages, setPackages] = useState(null);
  const [purchases, setPurchases] = useState([]);
  const [purchaseRead, setPurchaseRead] = useState({ status: "loading", version: null });
  const packageGeneration = useRef(0), purchaseGeneration = useRef(0);
  const refreshVersion = useRef(purchaseRefreshVersion);
  refreshVersion.current = purchaseRefreshVersion;
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  // FD-2026-09-27-37: the trainer types what they receive; the buyer-facing
  // Package Price (proceeds plus the 7% platform service fee) is shown as
  // they type, so nothing is a surprise after the first sale.
  const [form, setForm] = useState(EMPTY_FORM);
  // FF-14-R006: expiring credits are offered only while the API allows them;
  // undefined while that is being read, null when it is not offered.
  const [termsOptions, setTermsOptions] = useState(undefined);
  // Refunds (FD-2026-09-27-37 decision 4, Option C): the trainer picks how many
  // unused credits go back; the API says what the buyer receives and whether
  // the platform service fee is refunded or retained, and the trainer reads
  // that disclosure before committing. The buyer gets the same sentence.
  const [refunding, setRefunding] = useState(null);
  // FF-14-R006: expired credits held as a refund due, confirmed one purchase at a time.
  const [confirming, setConfirming] = useState(null);
  // FF-14-R007 (b): one removal of unused credits at a time, offered only where the server lists removals.
  const [removing, setRemoving] = useState(null);
  const [walletVersion, setWalletVersion] = useState(0);
  const proceedsCents = dollarsToCents(form.proceeds);
  const preview = packagePricing(proceedsCents);
  const editor = useFinanceEditor({ adapter: "trainer_package", form, setForm, emptyForm: EMPTY_FORM, label: "Lesson package", onRestore: () => setOpen(true), onLock: () => { packageGeneration.current+=1; purchaseGeneration.current+=1; setPackages(null); setPurchases([]); setRefunding(null); setConfirming(null); setPurchaseRead({status:"error",version:null}); }, onSuccess: () => { setOpen(false); load(); } });

  const { capture, requestConfig, setError: setRecoveryError } = editor;
  const wallets = useCreditWallets("/trainer/credit-wallets", walletVersion + purchaseRefreshVersion, requestConfig);
  const loadPackages = useCallback(() => {
    const current = capture(), generation = ++packageGeneration.current;
    if (!current()) return;
    return api.get("/trainer/packages", requestConfig).then((r) => { if (current() && generation === packageGeneration.current) setPackages(r.data); }).catch(() => { if (current() && generation === packageGeneration.current) setRecoveryError("Packages are unavailable."); });
  }, [capture, requestConfig, setRecoveryError]);
  const loadPurchases = useCallback(() => {
    const current = capture(), generation = ++purchaseGeneration.current, version = refreshVersion.current;
    if (!current()) return;
    setPurchaseRead({ status: "loading", version });
    return api.get("/trainer/package-purchases", requestConfig).then((r) => {
      if (!current() || generation !== purchaseGeneration.current || version !== refreshVersion.current) return;
      if (!Array.isArray(r.data)) throw new Error("Current package balances unavailable");
      setPurchases(r.data); setPurchaseRead({ status: "ready", version });
    }).catch(() => {
      if (current() && generation === purchaseGeneration.current && version === refreshVersion.current) setPurchaseRead({ status: "error", version });
    });
  }, [capture, requestConfig]);
  const load = useCallback(() => Promise.all([loadPackages(), loadPurchases()]), [loadPackages, loadPurchases]);
  useEffect(() => { loadPackages(); }, [loadPackages]);
  useEffect(() => {
    let live = true;
    api.get("/trainer/packages/terms-options", requestConfig).then((r) => { if (live) setTermsOptions(r.data?.credit_expiry?.available === true ? r.data.credit_expiry : null); })
      .catch(() => { if (live) setTermsOptions(null); });
    return () => { live = false; };
  }, [requestConfig]);
  useEffect(() => { loadPurchases(); }, [loadPurchases, purchaseRefreshVersion]);
  const purchasesCurrent = purchaseRead.status === "ready" && purchaseRead.version === purchaseRefreshVersion;
  const refundPurchase = refunding && purchases.find(p => p.id === refunding.id);
  const confirmPurchase = confirming && purchases.find(p => p.id === confirming.id);
  const refundCurrent = purchasesCurrent && refundPurchase?.status === "active" && !refundPurchase.financial_projection?.hold && (refundPurchase.lesson_credits_remaining ?? 0) > 0 && Boolean(refundPurchase.stripe_payment_intent_id);

  const submit = async (e) => {
    e.preventDefault();
    const credits = Number(form.lesson_credits);
    if (!form.name.trim() || !(proceedsCents > 0) || !(credits > 0) || !Number.isSafeInteger(credits)) {
      toast.error("Name, the amount you receive, and at least one lesson credit are required");
      return;
    }
    if (proceedsCents < MIN_TRAINER_PROCEEDS_CENTS) {
      toast.error(`The minimum you can receive for a package is ${centsToMoney(MIN_TRAINER_PROCEEDS_CENTS)}`);
      return;
    }
    const expiry = expiryToSend(form, termsOptions);
    if (expiry && expiry.error) { toast.error(expiry.error); return; }
    setSaving(true);
    try {
      if (!await editor.execute("create", { payload: {
        name: form.name.trim(),
        description: form.description.trim() || null,
        trainer_proceeds_cents: proceedsCents,
        lesson_credits: credits,
        ...(expiry ? { credit_expiry: expiry.terms } : {}),
      } })) return;
      toast.success("Package published");
      setForm(EMPTY_FORM);
      setOpen(false);
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not publish the package");
    } finally {
      setSaving(false);
    }
  };

  const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";

  if (editor.locked) return <p>Protected package inputs are locked. Reopen after signing in.</p>;
  return (
    <Card className={className} data-testid="trainer-packages-panel">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <div>
          <h2 className="font-display text-2xl">Lesson Packages</h2>
          <p className="text-sm text-equine-inkMuted mt-1">
            Clients buy a block of lesson credits; one credit comes off each time you complete a lesson for that rider.
          </p>
        </div>
        <button type="button" onClick={() => open ? editor.guardLeave(() => setOpen(false)) : setOpen(true)} className="btn-secondary inline-flex items-center gap-2" data-testid="trainer-package-new">
          <Plus className="w-4 h-4" /> {open ? "Close" : "New package"}
        </button>
      </div>

      <FinanceRecovery editor={editor} />
      {!purchasesCurrent && <div className="mb-3 text-sm text-equine-inkMuted" role="status">
        {purchaseRead.status === "error" ? "Package balances are unavailable. Your inputs are retained." : "Refreshing package balances…"}
        {purchaseRead.status === "error" && <button type="button" onClick={loadPurchases} className="btn-secondary ml-2 text-sm">Refresh package balances</button>}
      </div>}
      {open && (
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-5" data-testid="trainer-package-form">
          <fieldset disabled={editor.disabled} className="contents">
          <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Package name" className={`${input} md:col-span-2`} data-testid="trainer-package-name" />
          <input type="text" inputMode="decimal" min="10" step="0.01" value={form.proceeds} onChange={(e) => setForm({ ...form, proceeds: e.target.value })} placeholder="You receive (USD)" aria-label="You receive (USD)" className={input} data-testid="trainer-package-proceeds" />
          <input type="text" inputMode="decimal" min="1" step="1" value={form.lesson_credits} onChange={(e) => setForm({ ...form, lesson_credits: e.target.value })} placeholder="Lesson credits" className={input} data-testid="trainer-package-credits" />
          <textarea value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} placeholder="What the package includes (optional)" rows={2} className={`${input} md:col-span-4`} data-testid="trainer-package-description" />
          {(termsOptions || form.expires) && <ExpiryFields form={form} setForm={setForm} input={input} available={Boolean(termsOptions)} loading={termsOptions === undefined} />}
          <dl className="md:col-span-4 grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm rounded-lg border border-equine-graphite/50 px-3 py-2.5" data-testid="trainer-package-pricing-preview">
            <dt className="text-equine-inkMuted">You receive</dt>
            <dd className="text-equine-ivory text-right" data-testid="trainer-package-preview-proceeds">{centsToMoney(preview.trainer_proceeds_cents)}</dd>
            <dt className="text-equine-inkMuted">Platform service fee (7%, minimum $2.00)</dt>
            <dd className="text-equine-ivory text-right" data-testid="trainer-package-preview-fee">{centsToMoney(preview.platform_service_fee_cents)}</dd>
            <dt className="text-equine-inkMuted">Buyers see</dt>
            <dd className="text-equine-ivory text-right font-display text-[15px]" data-testid="trainer-package-preview-price">{centsToMoney(preview.package_price_cents)}</dd>
            <dd className="col-span-2 text-sm text-equine-inkMuted">The price buyers see includes the platform service fee. You receive the full amount you enter; minimum {centsToMoney(MIN_TRAINER_PROCEEDS_CENTS)} on new packages. Packages published before 28 September 2026 keep their price until you republish them.</dd>
          </dl>
          <div className="md:col-span-4">
            <button type="submit" disabled={saving} className="btn-primary inline-flex items-center gap-2" data-testid="trainer-package-submit">
              <Package className="w-4 h-4" /> {saving ? "Publishing…" : "Publish package"}
            </button>
          </div>
          </fieldset>
        </form>
      )}

      {packages === null && <div className="text-sm text-equine-inkMuted">Loading…</div>}
      {packages && packages.length === 0 && (
        <div className="text-sm text-equine-inkMuted" data-testid="trainer-packages-empty">No packages yet. Publish one to let your clients buy lesson credits.</div>
      )}
      {packages && packages.length > 0 && (
        <div className="space-y-2" data-testid="trainer-packages-list">
          {packages.map((p) => (
            <div key={p.id} className="py-3 hairline flex items-start justify-between gap-3" data-testid={`trainer-package-${p.id}`}>
              <div>
                <div className="text-equine-ivory text-[15px]">{p.name}</div>
                {p.description && <div className="text-sm text-equine-inkMuted mt-0.5">{p.description}</div>}
                <div className="text-sm text-equine-inkMuted mt-1">{p.lesson_credits} lesson credit{p.lesson_credits === 1 ? "" : "s"}</div>
                {describeTerms(p.credit_expiry) && <div className="text-sm text-equine-inkMuted mt-1" data-testid={`trainer-package-terms-${p.id}`}>{describeTerms(p.credit_expiry)}</div>}
              </div>
              <div className="text-right shrink-0">
                <div className="font-display text-xl text-equine-ivory" data-testid={`trainer-package-price-${p.id}`}>{money(p.price)}</div>
                {p.trainer_proceeds_cents != null && (
                  <div className="text-sm text-equine-inkMuted" data-testid={`trainer-package-proceeds-${p.id}`}>you receive {centsToMoney(p.trainer_proceeds_cents)}</div>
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
              <div key={s.id} className="py-2 hairline text-sm" data-testid={`trainer-package-sale-${s.id}`}>
                <div className="flex items-center justify-between gap-3 flex-wrap">
                  <div className="text-equine-ink">{s.package_name} <span className="text-equine-inkMuted">· {money(s.price)}</span></div>
                  <div className="flex items-center gap-2">
                    {purchasesCurrent ? <>
                    <span className="text-[color:var(--es-text)]">{s.financial_projection?.hold ? "Needs review" : s.lesson_credits_remaining ?? 0}/{s.lesson_credits_total ?? 0} credits left</span>
                    <StatusPill tone={PURCHASE_TONE[s.status] || "neutral"}>{purchaseLabel(s)}</StatusPill>
                    </> : <span className="text-equine-inkMuted">Current balance unavailable</span>}
                    {purchasesCurrent && s.status === "active" && !s.financial_projection?.hold && (s.lesson_credits_remaining ?? 0) > 0 && s.stripe_payment_intent_id && (
                      <button type="button" disabled={Boolean(refunding || confirming || removing)} onClick={() => setRefunding((cur) => cur || s)} className="btn-secondary text-sm !py-1.5 !px-2.5 inline-flex items-center gap-1 disabled:opacity-40" data-testid={`trainer-package-refund-${s.id}`}>
                        <Undo2 className="w-3.5 h-3.5" /> Refund
                      </button>
                    )}
                    {purchasesCurrent && s.status === "active" && !s.financial_projection?.hold && (s.lesson_credits_remaining ?? 0) > 0 && Array.isArray(s.credit_removals) && (
                      <button type="button" disabled={Boolean(refunding || confirming || removing)} onClick={() => setRemoving((cur) => cur || s)}
                        aria-label={`Remove Credits from ${s.package_name || "this purchase"}`}
                        className="btn-secondary text-sm !py-1.5 !px-2.5 disabled:opacity-40" data-testid={`trainer-package-remove-${s.id}`}>Remove Credits</button>
                    )}
                  </div>
                </div>
                {purchasesCurrent && purchaseExpiry(s) && (
                  <div className={`text-sm mt-1 ${purchaseExpiry(s).expired ? "text-equine-clay" : "text-equine-inkMuted"}`} data-testid={`trainer-package-sale-expiry-${s.id}`}>
                    {purchaseExpiry(s).text}
                    {/* Before the expiry is applied the credits are still on the purchase; once applied they are held below for confirmation. */}
                    {purchaseExpiry(s).expired && !purchaseExpiry(s).review && (s.lesson_credits_remaining ?? 0) > 0 && s.credit_expiry?.at_expiry === "refund" && ` Refund due as ${s.credit_expiry.refund_form === "cash" ? "cash" : "account credit"} once the expiry is applied; you then confirm it here.`}
                  </div>
                )}
                {purchasesCurrent && refundDue(s).held && (
                  <div className="text-sm mt-1 text-equine-clay flex flex-wrap items-center gap-2" data-testid={`trainer-package-sale-due-${s.id}`}>
                    <span>Expired credits to return: {[refundDue(s).cashCredits > 0 && `${refundDue(s).cashCredits} as cash`, refundDue(s).creditCredits > 0 && `${refundDue(s).creditCredits} as account credit`].filter(Boolean).join(", ")}. Waiting for your confirmation.</span>
                    {s.financial_projection?.hold
                      ? <span data-testid={`trainer-package-due-hold-${s.id}`}>This purchase needs review before its refund can be confirmed.</span>
                      : <button type="button" disabled={Boolean(refunding || confirming || removing)} onClick={() => setConfirming((cur) => cur || s)} className="btn-secondary text-sm !py-1 !px-2.5 disabled:opacity-40" data-testid={`trainer-package-due-review-${s.id}`}>Review and confirm</button>}
                  </div>
                )}
                {purchasesCurrent && refundDue(s).creditedCredits > 0 && (
                  <div className="text-sm text-equine-inkMuted mt-1" data-testid={`trainer-package-sale-credited-${s.id}`}>
                    {refundDue(s).creditedCredits} expired credit{refundDue(s).creditedCredits === 1 ? "" : "s"} returned as account credit ({centsToMoney(refundDue(s).creditedCents)})
                  </div>
                )}
                {purchasesCurrent && s.refunded_amount_cents > 0 && (
                  <div className="text-sm text-equine-inkMuted mt-1" data-testid={`trainer-package-sale-refunded-${s.id}`}>
                    Refunded {centsToMoney(s.refunded_amount_cents)}{s.platform_fee_retained_cents > 0 ? `; platform service fee ${centsToMoney(s.platform_fee_retained_cents)} retained` : ""}
                  </div>
                )}
                {purchasesCurrent && <PackageCreditHistory purchase={s} testId={`trainer-package-sale-history-${s.id}`} />}
              </div>
            ))}
          </div>
        </div>
      )}
      {removing && <RemoveCreditsSheet key={removing.id} purchase={purchases.find((p) => p.id === removing.id) || removing}
        scope={{ capture, requestConfig }} onDone={() => { setRemoving(null); load(); }} refresh={() => load()} onCancel={() => setRemoving(null)} />}
      {/* One purchase action at a time: each button above waits while another is open, and this says why. */}
      {(refunding || confirming || removing) && <p role="status" className="text-sm text-equine-inkMuted mt-3">
        {removing ? "Finish or cancel removing credits before starting anything else." : "Finish or cancel the current refund before opening another."}</p>}
      {confirming && <RefundDueSheet key={confirming.id} purchase={confirmPurchase || confirming} accountCredit={wallets.status}
        balanceCurrent={Boolean(purchasesCurrent && confirmPurchase && refundDue(confirmPurchase).held && !confirmPurchase.financial_projection?.hold)}
        onDone={() => { setConfirming(null); setWalletVersion((v) => v + 1); load(); }} onCancel={() => setConfirming(null)}
        onRefresh={() => { setWalletVersion((v) => v + 1); loadPurchases(); }} />}
      <CreditWalletList title="Client Credit" wallets={wallets.wallets} nameKey="payer_name" fallbackName="A client" spendScope={wallets.spend_scope} showScope testId="trainer-credit-wallets" />
      {refunding && <RefundSheet purchase={refundPurchase || refunding} balanceCurrent={Boolean(refundCurrent)} onDone={() => { setRefunding(null); load(); }} onCancel={() => setRefunding(null)} />}
    </Card>
  );
}

const EMPTY_FORM = { name: "", description: "", proceeds: "", lesson_credits: "", expires: false, expires_after_days: "", at_expiry: "forfeit", refund_form: "" };

function ExpiryFields({ form, setForm, input, available, loading }) {
  const set = (patch) => setForm({ ...form, ...patch });
  const id = useId();
  const radio = (name, value, label, checked, onChange, testId) => (
    <label className="inline-flex items-center gap-2 text-sm text-equine-ink mr-4">
      <input type="radio" name={`${id}-${name}`} value={value} checked={checked} onChange={onChange} data-testid={testId} /> {label}
    </label>
  );
  const legend = "text-sm text-equine-inkMuted mb-1";
  return (
    <fieldset className="md:col-span-4 rounded-lg border border-equine-graphite/50 px-3 py-2.5 space-y-2" data-testid="trainer-package-expiry">
      <legend className="sr-only">Credit expiry</legend>
      {!available && !loading && <p role="status" className="text-sm text-equine-clay" data-testid="trainer-package-expiry-unavailable">Expiring credits are not available right now. Untick the box to publish credits that never expire.</p>}
      <label className="inline-flex items-center gap-2 text-sm text-equine-ivory">
        <input type="checkbox" checked={form.expires} onChange={(e) => set({ expires: e.target.checked })} data-testid="trainer-package-expires" />
        Lesson credits expire
      </label>
      {!form.expires && <p className="text-sm text-equine-inkMuted">Unticked, credits never expire.</p>}
      {form.expires && available && <>
        <label className="block text-sm text-equine-inkMuted">Days after the credits are issued
          <input type="text" inputMode="numeric" value={form.expires_after_days} onChange={(e) => set({ expires_after_days: e.target.value })} className={`${input} block mt-1 max-w-[10rem]`} data-testid="trainer-package-expiry-days" />
        </label>
        <fieldset>
          <legend className={legend}>At expiry, unused credits are</legend>
          {radio("at-expiry", "forfeit", "Forfeit", form.at_expiry !== "refund", () => set({ at_expiry: "forfeit", refund_form: "" }), "trainer-package-expiry-forfeit")}
          {radio("at-expiry", "refund", "Refunded", form.at_expiry === "refund", () => set({ at_expiry: "refund" }), "trainer-package-expiry-refund")}
        </fieldset>
        {form.at_expiry === "refund" && <fieldset>
          <legend className={legend}>Refund as</legend>
          {radio("refund-form", "account_credit", "Account credit", form.refund_form === "account_credit", () => set({ refund_form: "account_credit" }), "trainer-package-refund-credit")}
          {radio("refund-form", "cash", "Cash", form.refund_form === "cash", () => set({ refund_form: "cash" }), "trainer-package-refund-cash")}
          <p className="text-sm text-equine-inkMuted mt-1">Refunds at expiry wait for your confirmation.</p>
        </fieldset>}
      </>}
    </fieldset>
  );
}

function RefundSheet({ purchase, balanceCurrent = true, onDone, onCancel }) {
  const max = purchase.lesson_credits_remaining ?? 0;
  const [credits, setCredits] = useState(String(max));
  const [reason, setReason] = useState("");
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const n = Number(credits);
  const privateForm = useMemo(() => ({ credits, reason }), [credits, reason]);
  const editor = useFinanceEditor({ adapter: "trainer_package_refund", subjectId: purchase.id, recordId: purchase.id, form: privateForm,
    setForm: (value) => { setCredits(value.credits); setReason(value.reason); }, emptyForm: { credits: String(max), reason: "" },
    label: "Package refund details", onRestore: () => setPlan(null), onLock: () => setPlan(null), onSuccess: () => onDone() });

  const { capture, requestConfig } = editor;
  useEffect(() => {
    setPlan(null);
    if (!balanceCurrent) return undefined;
    if (!(n >= 1 && n <= max) || !Number.isSafeInteger(n)) { setPlan(null); return undefined; }
    let live = true; const current = capture();
    api.get(`/trainer/package-purchases/${purchase.id}/refund-preview`, { ...requestConfig, params: { lesson_credits: n } })
      .then((r) => { if (live && current()) { setPlan(r.data); setError(null); } })
      .catch((err) => { if (live && current()) { setPlan(null); setError(err?.response?.data?.detail || "Could not price this refund"); } });
    return () => { live = false; };
  }, [n, max, purchase.id, balanceCurrent, capture, requestConfig]);

  const submit = async () => {
    if (!reason.trim()) { toast.error("Give the buyer a reason"); return; }
    if (!plan || !balanceCurrent) return;
    setBusy(true);
    try {
      if (!await editor.execute("refund", { target_id: purchase.id, payload: { lesson_credits: n, reason: reason.trim() } })) return;
      toast.success("Refund request recorded. Review its processor status before any further action.");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "The refund could not be issued");
    } finally {
      setBusy(false);
    }
  };

  const input = "bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-sm min-h-[40px]";
  if (editor.locked) return <p>Protected refund inputs are locked.</p>;
  return (
    <div className="mt-2 rounded-lg border border-equine-graphite/50 px-3 py-3 space-y-2" data-testid={`trainer-package-refund-sheet-${purchase.id}`}>
      <FinanceRecovery editor={editor} />
      {!balanceCurrent && <p role="status">The current package balance or refund eligibility needs review. Your refund inputs are retained.</p>}
      <fieldset disabled={editor.disabled}>
      <div className="flex flex-wrap items-center gap-3">
        <label className="text-sm text-equine-inkMuted">
          Lesson credits to refund {balanceCurrent ? `(of ${max} unused)` : "(current balance unavailable)"}
          <input type="text" inputMode="decimal" min="1" max={max} step="1" value={credits} onChange={(e) => setCredits(e.target.value)} className={`${input} block mt-1 w-28`} data-testid={`trainer-package-refund-credits-${purchase.id}`} />
        </label>
        <label className="text-sm text-equine-inkMuted flex-1 min-w-[200px]">
          Reason the buyer will see
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Rider moved away" className={`${input} block mt-1 w-full`} data-testid={`trainer-package-refund-reason-${purchase.id}`} />
        </label>
      </div>
      {plan && balanceCurrent && (
        <div className="text-sm text-equine-inkMuted rounded-lg bg-equine-soft/60 px-3 py-2" data-testid={`trainer-package-refund-preview-${purchase.id}`}>
          <div>Buyer receives <span className="text-equine-ivory">{centsToMoney(plan.refund_cents)}</span>. Comes out of your proceeds: {centsToMoney(plan.proceeds_refunded_cents)}.</div>
          <div className="mt-1">{plan.disclosure}</div>
        </div>
      )}
      {error && <div className="text-sm text-equine-clay" role="alert">{error}</div>}
      <div className="flex gap-2">
        <button type="button" disabled={busy || !plan || !balanceCurrent} onClick={submit} className="btn-primary text-sm !py-2 !px-3 disabled:opacity-40" data-testid={`trainer-package-refund-submit-${purchase.id}`}>{busy ? "Refunding…" : "Issue refund"}</button>
        <button type="button" onClick={() => editor.guardLeave(onCancel)} className="btn-secondary text-sm !py-2 !px-3">Cancel</button>
      </div>
      </fieldset>
    </div>
  );
}
