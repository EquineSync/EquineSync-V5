import React, { useMemo, useRef, useState } from "react";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

export const validBillingAgeEligibility = (value) => value &&
  ["eligible", "confirmation_required", "review_required", "unavailable"].includes(value.status) &&
  typeof value.eligible === "boolean" && typeof value.can_confirm === "boolean" &&
  typeof value.policy_id === "string" && Boolean(value.policy_id) &&
  value.eligible === (value.status === "eligible") &&
  value.can_confirm === (value.status === "confirmation_required") &&
  [null, "established_adult", "self_declared"].includes(value.evidence_method) &&
  (value.reason == null || typeof value.reason === "string");

const validBirthdate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value || "") &&
  !Number.isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;

export default function BillingAgeConfirmation({ eligibility, onConfirmed }) {
  const { user } = useAuth();
  const emptyForm = { birthdate: "", confirm_accuracy: false, policy_id: eligibility.policy_id };
  const [form, setForm] = useState(emptyForm);
  const [pendingConfirmation, setPending] = useState(null);
  const [completedReceipt, setCompletedReceipt] = useState(null);
  const [cleanupNeeded, setCleanupNeeded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const pendingRef = useRef(null);
  const scope = useOperationalContext(() => {
    gate.current = false; pendingRef.current = null; setPending(null); setCompletedReceipt(null); setCleanupNeeded(false); setForm(emptyForm); setBusy(false); setError("");
  });
  const value = useMemo(() => ({ form, pendingConfirmation }), [form, pendingConfirmation]);
  const recovery = useProtectedDraft({ adapter: "billing_age_confirmation", subjectId: user?.id,
    sourceVersion: eligibility.policy_id, value, label: "Billing eligibility confirmation", enabled: !scope.locked,
    onRestore: (saved) => {
      setForm({ ...emptyForm, ...saved.form, confirm_accuracy: false });
      pendingRef.current = saved.pendingConfirmation || null; setPending(pendingRef.current); setCompletedReceipt(null); setCleanupNeeded(false);
    }, onLock: scope.lock,
    onDiscard: () => { setForm(emptyForm); setPending(null); setCompletedReceipt(null); setCleanupNeeded(false); pendingRef.current = null; setError(""); },
    onSubmit: async () => { setError("Review the declaration and use Confirm billing eligibility. Saving a private draft does not confirm it."); return false; },
  });
  const refreshConfirmed = async (receipt, current) => {
    if (current()) setError("");
    try { await onConfirmed(receipt.eligibility); }
    catch { if (current()) setError("Your confirmation was recorded. Billing access could not refresh. Refresh billing access to check its current status."); }
  };
  const cleanUpAndRefresh = async (receipt, current) => {
    const cleaned = await recovery.complete();
    if (!current()) return false;
    if (cleaned !== true) {
      setCleanupNeeded(true);
      setError("The confirmation was recorded, but private draft cleanup needs attention. Retry cleanup here; do not submit another confirmation.");
      return false;
    }
    setCleanupNeeded(false); setError("");
    pendingRef.current = null; setPending(null); setForm(emptyForm);
    await refreshConfirmed(receipt, current);
    return true;
  };
  const finish = async (receipt, requestId, current) => {
    if (receipt?.state !== "completed" || receipt.request_id !== requestId || !validBillingAgeEligibility(receipt.eligibility)) {
      throw new Error("Confirmation is not yet verified. Check this same request again; no new confirmation has been submitted.");
    }
    setCompletedReceipt(receipt);
    return cleanUpAndRefresh(receipt, current);
  };
  const retryCleanup = async () => {
    if (gate.current || scope.locked || !completedReceipt) return;
    gate.current = true; setBusy(true); const current = scope.capture();
    try { if (cleanupNeeded) await cleanUpAndRefresh(completedReceipt, current); else await refreshConfirmed(completedReceipt, current); }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const check = async () => {
    if (gate.current || scope.locked || !pendingRef.current) return false;
    const requestId = pendingRef.current.request_id;
    gate.current = true; setBusy(true); setError(""); const current = scope.capture();
    try {
      const { data } = await api.get(`/billing/age-confirmation/receipts/${encodeURIComponent(requestId)}`, scope.requestConfig);
      if (!current()) return false;
      return await finish(data, requestId, current);
    } catch (failure) {
      if (current()) setError(failure?.response?.status === 404
        ? "No completed confirmation was found for this request. Keep this draft and check again; another confirmation has not been submitted."
        : "The confirmation outcome is still unverified. Check this same request again; another confirmation has not been submitted.");
    } finally { if (current()) { gate.current = false; setBusy(false); } }
    return false;
  };
  const confirm = async (event) => {
    event?.preventDefault();
    if (pendingRef.current) return check();
    if (gate.current || scope.locked || !recovery.ready || !eligibility.can_confirm) return false;
    if (!validBirthdate(form.birthdate) || !form.confirm_accuracy || form.policy_id !== eligibility.policy_id) {
      setError("Enter your date of birth and confirm that it is accurate before continuing."); return false;
    }
    const requestId = globalThis.crypto?.randomUUID?.();
    if (!requestId) { setError("Secure confirmation is unavailable in this browser. Keep your private draft and try again in a supported browser."); return false; }
    gate.current = true; setBusy(true); setError(""); const current = scope.capture(); let submitted = false;
    const pending = { request_id: requestId, state: "unknown" };
    try {
      await recovery.preserve({ form, pendingConfirmation: pending });
      if (!current()) return false;
      pendingRef.current = pending; setPending(pending); submitted = true;
      const { data } = await api.post("/billing/age-confirmation", { ...form, request_id: requestId }, scope.requestConfig);
      if (!current()) return false;
      return await finish(data, requestId, current);
    } catch (failure) {
      if (!current()) return false;
      const status = failure?.response?.status;
      if (!submitted || [400, 403, 404, 409, 422].includes(status)) {
        const retained = { ...form, confirm_accuracy: false };
        // A definitive rejection retains the raw date privately, but requires a
        // fresh declaration. If preservation fails, keep the request for review.
        if (submitted) {
          try { await recovery.preserve({ form: retained, pendingConfirmation: null }); }
          catch { setError("The confirmation was declined, but its private draft needs attention. Keep this page open and check the existing request."); return false; }
          if (!current()) return false;
        }
        pendingRef.current = null; setPending(null); setForm(retained);
        const detail = failure?.response?.data?.detail;
        setError(typeof detail === "string" ? detail : !submitted
          ? "Private recovery could not preserve this confirmation. Nothing was submitted. Keep this page open."
          : "Billing eligibility could not be confirmed. Review the account information before trying again.");
      } else setError("The confirmation outcome is unverified. Check this same request before doing anything else; no automatic retry will occur.");
    } finally { if (current()) { gate.current = false; setBusy(false); } }
    return false;
  };
  if (scope.locked) return <p>Billing confirmation is locked. Reopen after signing in.</p>;
  if (eligibility.eligible && !pendingConfirmation && !completedReceipt) return null;
  return <section className="rounded-xl border border-equine-hairline p-5 my-5" aria-labelledby="billing-age-title">
    <h2 id="billing-age-title" className="font-display text-2xl">Confirm your billing eligibility</h2>
    <p className="mt-2">Confirm your date of birth to set up your own billing. This is a self-declaration for billing only; it does not verify your identity or grant access to anyone else&apos;s records.</p>
    <p className="text-sm mt-2">Your date of birth is used for this age check. It is not added to your profile. Unfinished input is kept in your private draft.</p>
    <RecoveryStatus recovery={recovery} className="my-3" />
    {completedReceipt ? <div role="status" className="my-3">
      <p>{completedReceipt.eligibility.eligible ? "Your age declaration is confirmed for billing. Other billing permissions still apply." : "Your confirmation request was recorded. Current billing eligibility needs review."}</p>
      <button type="button" className="btn-secondary mt-2" disabled={busy || scope.locked} onClick={retryCleanup}>{cleanupNeeded ? "Retry private draft cleanup" : "Refresh billing access"}</button>
    </div> : pendingConfirmation ? <div role="status" className="my-3">
      <p>A confirmation request needs an outcome check. Restoring this draft does not submit it again.</p>
      <button type="button" className="btn-secondary mt-2" disabled={busy || scope.locked} onClick={check}>Check confirmation outcome</button>
    </div> : <form noValidate onSubmit={confirm} className="mt-4 space-y-3">
      <fieldset disabled={busy || !recovery.ready || !eligibility.can_confirm} className="space-y-3">
        <label className="block">Your date of birth<input type="date" autoComplete="bday" value={form.birthdate}
          onChange={(event) => setForm((previous) => ({ ...previous, birthdate: event.target.value, confirm_accuracy: false }))}
          className="block mt-1 min-h-[44px] rounded-lg border border-equine-hairline px-3 py-2" /></label>
        <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={form.confirm_accuracy}
          onChange={(event) => setForm((previous) => ({ ...previous, confirm_accuracy: event.target.checked }))} />
          <span>I confirm this is my date of birth and that it is accurate.</span></label>
        <button type="submit" className="btn-primary" disabled={!validBirthdate(form.birthdate) || !form.confirm_accuracy}>
          {busy ? "Confirming…" : "Confirm billing eligibility"}
        </button>
      </fieldset>
    </form>}
    {error && <p role="alert" className="mt-3 text-equine-clay">{error}</p>}
  </section>;
}
