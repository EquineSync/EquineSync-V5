/**
 * FF-14-R006: expired lesson credits that a trainer's terms return, and the
 * account credit that holds them (founder, 31 Oct 2026). At expiry the API moves
 * unused credits into held refund entries (core/trainer_package_expiry.py);
 * nothing reaches the buyer until the trainer confirms here:
 *   - cash: the same refund command as any package refund, naming the held entry;
 *   - account credit: the buyer's wallet with this trainer is credited, no money
 *     moves (core/trainer_credit_ledger.py, behind FINANCE_FEATURES=account_credit).
 * What a credit is worth and what it may be spent on wait on founder question
 * C14, so the API refuses the credit confirmation until then and this screen
 * shows that refusal as returned.
 */
import React, { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "./FinanceRecovery";
import { centsToMoney } from "../lib/trainerPackagePricing";

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const credits = (list) => list.reduce((t, e) => t + (Number.isSafeInteger(e.credits) ? e.credits : 0), 0);
const detail = (err, fallback) => (typeof err?.response?.data?.detail === "string" ? err.response.data.detail : fallback);

// A purchase's held refund entries by form, and what was already given as credit.
export function refundDue(purchase) {
  const entries = Array.isArray(purchase?.refund_due) ? purchase.refund_due.filter(Boolean) : [];
  const held = (form) => entries.filter((e) => e.state === "due" && e.refund_form === form);
  const cash = held("cash"), credit = held("account_credit");
  const credited = entries.filter((e) => e.state === "credited");
  return {
    cash, credit, cashCredits: credits(cash), creditCredits: credits(credit),
    held: cash.length + credit.length > 0,
    creditedCredits: credits(credited),
    creditedCents: credited.reduce((t, e) => t + (Number.isSafeInteger(e.credit_cents) ? e.credit_cents : 0), 0),
  };
}

// The trainer reviews a purchase's held refund and confirms it as its terms say.
export function RefundDueSheet({ purchase, accountCredit, onDone, onCancel }) {
  const due = refundDue(purchase);
  const cashEntry = due.cash[0]?.id, creditEntry = due.credit[0]?.id;
  const [reason, setReason] = useState("");
  const [plan, setPlan] = useState(null);
  const [cashError, setCashError] = useState(null);
  const [creditError, setCreditError] = useState(null);
  const [busy, setBusy] = useState(false);
  const privateForm = useMemo(() => ({ reason }), [reason]);
  const editor = useFinanceEditor({ adapter: "trainer_package_refund", subjectId: purchase.id, recordId: purchase.id, form: privateForm,
    setForm: (value) => setReason(value.reason), emptyForm: { reason: "" },
    label: "Expired-credit refund details", onRestore: () => setPlan(null), onLock: () => setPlan(null), onSuccess: () => onDone() });

  const { capture, requestConfig } = editor;
  useEffect(() => {
    setPlan(null);
    if (!cashEntry) return undefined;
    let live = true; const current = capture();
    api.get(`/trainer/package-purchases/${purchase.id}/refund-preview`, { ...requestConfig, params: { refund_due_entry_id: cashEntry } })
      .then((r) => { if (live && current()) { setPlan(r.data); setCashError(null); } })
      .catch((err) => { if (live && current()) { setPlan(null); setCashError(detail(err, "Could not price this refund")); } });
    return () => { live = false; };
  }, [cashEntry, purchase.id, capture, requestConfig]);

  const needReason = () => {
    if (reason.trim()) return false;
    toast.error("Give the buyer a reason");
    return true;
  };
  const confirmCash = async () => {
    if (needReason() || !plan) return;
    setBusy(true);
    try {
      if (!await editor.execute("refund", { target_id: purchase.id, payload: { refund_due_entry_id: cashEntry, reason: reason.trim() } })) return;
      toast.success("Refund request recorded. Review its processor status before any further action.");
    } catch (err) {
      toast.error(detail(err, "The refund could not be issued"));
    } finally {
      setBusy(false);
    }
  };
  const confirmCredit = async () => {
    if (needReason()) return;
    setBusy(true); setCreditError(null);
    try {
      const { data } = await api.post(`/trainer/package-purchases/${purchase.id}/refund-due/credit`,
        { refund_due_entry_id: creditEntry, reason: reason.trim() }, requestConfig);
      toast.success(`${centsToMoney(data?.credit_cents ?? 0)} of account credit recorded for the buyer.`);
      onDone();
    } catch (err) {
      // Includes the refusal while founder question C14 is open, shown as the API words it.
      setCreditError(detail(err, "The account credit could not be recorded"));
    } finally {
      setBusy(false);
    }
  };

  const input = "bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13px] min-h-[40px]";
  const section = "rounded-lg bg-equine-soft/60 px-3 py-2 text-[12.5px] text-equine-platinum/80 space-y-1.5";
  if (editor.locked) return <p>Protected refund inputs are locked.</p>;
  return (
    <div className="mt-2 rounded-lg border border-equine-graphite/50 px-3 py-3 space-y-2" data-testid={`trainer-package-due-sheet-${purchase.id}`}>
      <FinanceRecovery editor={editor} />
      <p className="text-[12.5px] text-equine-platinum/75">These lesson credits expired unused and your terms return them. Nothing reaches the buyer until you confirm.</p>
      <fieldset disabled={editor.disabled} className="space-y-2">
        <label className="block text-[12px] text-equine-platinum/65">
          Reason the buyer will see
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Credits expired; returned per my terms" className={`${input} block mt-1 w-full`} data-testid={`trainer-package-due-reason-${purchase.id}`} />
        </label>
        {due.cashCredits > 0 && (
          <div className={section} data-testid={`trainer-package-due-cash-${purchase.id}`}>
            <div className="text-equine-ivory">As a cash refund: {plural(due.cashCredits, "lesson credit")}</div>
            {plan && <div data-testid={`trainer-package-due-cash-preview-${purchase.id}`}>
              <div>Buyer receives <span className="text-equine-ivory">{centsToMoney(plan.refund_cents)}</span>. Comes out of your proceeds: {centsToMoney(plan.proceeds_refunded_cents)}.</div>
              <div className="mt-1">{plan.disclosure}</div>
            </div>}
            {cashError && <div className="text-equine-amber" role="alert">{cashError}</div>}
            <button type="button" disabled={busy || !plan} onClick={confirmCash} className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40" data-testid={`trainer-package-due-cash-submit-${purchase.id}`}>{busy ? "Working…" : "Confirm cash refund"}</button>
          </div>
        )}
        {due.creditCredits > 0 && (
          <div className={section} data-testid={`trainer-package-due-credit-${purchase.id}`}>
            <div className="text-equine-ivory">As account credit: {plural(due.creditCredits, "lesson credit")}</div>
            {accountCredit === "on" && <>
              <div>The buyer's account credit with you goes up. No money moves now, and no fee applies when they spend it.</div>
              {creditError && <div className="text-equine-amber" role="alert" data-testid={`trainer-package-due-credit-error-${purchase.id}`}>{creditError}</div>}
              <button type="button" disabled={busy} onClick={confirmCredit} className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40" data-testid={`trainer-package-due-credit-submit-${purchase.id}`}>{busy ? "Working…" : "Confirm as account credit"}</button>
            </>}
            {accountCredit !== "on" && <div role="status" data-testid={`trainer-package-due-credit-unavailable-${purchase.id}`}>
              {accountCredit === "off" ? "Account credit is not available yet. These credits stay held until it is."
                : accountCredit === "loading" ? "Checking whether account credit is available…"
                  : "Account credit is unavailable right now. These credits stay held; try again later."}
            </div>}
          </div>
        )}
        <button type="button" onClick={() => editor.guardLeave(onCancel)} className="btn-secondary text-[12px] !py-2 !px-3">Close</button>
      </fieldset>
    </div>
  );
}
