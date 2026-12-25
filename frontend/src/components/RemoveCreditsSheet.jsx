import React, { useId, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { newRequestId, refusalText } from "../lib/recordWrites";

// FF-14-R007 (b): the purchase's own trainer removes lesson credits no lesson used, with a reason the buyer reads in
// Credit History (POST /trainer/package-purchases/{id}/remove-credits). Removed credits are gone for good: they can't
// be refunded. The balance the trainer read is sent too, so a change since is refused, never removed against.
// A lost answer is asked again with the same request, so it is never removed twice. A refusal of that second ask
// doesn't prove the first did nothing, so it never says nothing was removed: the list is read again.
// The buyer is told in their notices. The answer's notice says whether that notice is written yet; the words never
// say it was sent, and an answer that doesn't say adds nothing about it.
const NOTICE = {
  written: "The buyer’s notice is in their notices.",
  owed: "The buyer’s notice isn’t written yet. It will be tried again.",
};
const UNSURE = [408, 429];
const UNCONFIRMED = "We couldn’t confirm this removal. Check again. It won’t be removed twice.";
const UNKNOWN = "We couldn’t confirm whether credits were removed. Check the purchase before you try again.";

export default function RemoveCreditsSheet({ purchase, scope, onDone, refresh, onCancel }) {
  const left = purchase.lesson_credits_remaining;
  const [credits, setCredits] = useState("1");
  const [reason, setReason] = useState("");
  const [understood, setUnderstood] = useState(false);
  const [sent, setSent] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const countId = useId(), reasonId = useId(), confirmId = useId();
  const n = Number(credits);
  const valid = Number.isSafeInteger(n) && n >= 1 && n <= left && reason.trim().length > 0;

  const send = async () => {
    if (busy || (!sent && !(valid && understood))) return;
    const retry = Boolean(sent);
    const body = sent || { request_id: newRequestId(), credits: n, reason: reason.trim(), remaining_seen: left };
    const current = scope.capture();
    setBusy(true); setError(""); setSent(body);
    try {
      const { data } = await api.post(`/trainer/package-purchases/${encodeURIComponent(purchase.id)}/remove-credits`, body, scope.requestConfig);
      if (!current()) return;
      if (data?.credits_removed !== body.credits || !Number.isSafeInteger(data?.lesson_credits_remaining)) throw new Error("The removal was not confirmed");
      const told = ["written", "owed"].includes(data?.notice) ? ` ${NOTICE[data.notice]}` : "";
      toast.success(`${body.credits} credit${body.credits === 1 ? "" : "s"} removed.${told}`);
      onDone();
    } catch (err) {
      if (!current()) return;
      const status = err?.response?.status;
      if (status >= 400 && status < 500 && !UNSURE.includes(status)) {
        setSent(null);
        setError(retry ? UNKNOWN : refusalText(err, "No credits were removed."));
        refresh();
      } else {
        setError(UNCONFIRMED);
      }
    } finally {
      if (current()) setBusy(false);
    }
  };

  const field = "bg-equine-soft border border-equine-field rounded-lg px-3 py-2 text-sm text-equine-ink";
  return (
    <div className="mt-2 rounded-lg border border-equine-hairline px-3 py-3 space-y-2 text-sm" data-testid={`trainer-package-remove-sheet-${purchase.id}`}>
      <h3 className="font-semibold text-equine-ink">Remove Credits</h3>
      <p>Remove credits no lesson used, for example a missed or cancelled lesson. {purchase.package_name || "This purchase"} has {left} credit{left === 1 ? "" : "s"} left.
        Removed credits are gone for good: they can’t be refunded or given back. The buyer is told in their notices and sees the reason in the purchase’s Credit History.</p>
      <fieldset disabled={busy || Boolean(sent)} className="space-y-2">
        <label htmlFor={countId} className="block">Credits to remove</label>
        <input id={countId} type="text" inputMode="numeric" value={credits} onChange={(e) => setCredits(e.target.value)} className={`${field} w-28`} />
        <label htmlFor={reasonId} className="block">Reason the buyer will read</label>
        <textarea id={reasonId} rows={2} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} className={`${field} w-full`} />
        <label htmlFor={confirmId} className="flex items-start gap-2">
          <input id={confirmId} type="checkbox" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} className="mt-1" />
          <span>I understand these credits can’t be refunded or given back.</span>
        </label>
      </fieldset>
      {error && <p role="alert">{error}</p>}
      <div className="flex gap-2">
        <button type="button" className="btn-primary text-sm !py-2 !px-3" disabled={busy || (!sent && !(valid && understood))} onClick={send}>
          {sent ? "Check Again" : "Remove Credits"}</button>
        {!sent && <button type="button" className="btn-secondary text-sm !py-2 !px-3" disabled={busy} onClick={onCancel}>Cancel</button>}
      </div>
    </div>
  );
}
