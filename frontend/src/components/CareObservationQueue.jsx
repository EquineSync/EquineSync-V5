import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { operationError, useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-38-R011 B2: care observations staff sent from barn walk notes, for a care editor (barn manager or
// admin) to record on the horse's daily checks or dismiss with a reason. A pending one is not a care record.
export default function CareObservationQueue() {
  const [allowed, setAllowed] = useState(false);
  const [rows, setRows] = useState(null);
  const [error, setError] = useState("");
  const scope = useOperationalContext(() => { setAllowed(false); setRows(null); setError(""); });
  const load = async () => {
    const current = scope.capture(); setError("");
    try {
      const caps = await api.get("/ai/barn-walk/capabilities", scope.requestConfig);
      if (!current()) return;
      if (!caps.data?.may_review_care) { setAllowed(false); return; }
      setAllowed(true);
      const { data } = await api.get("/ai/barn-walk/proposals", { ...scope.requestConfig, params: { status: "pending" } });
      if (current()) setRows(Array.isArray(data?.proposals) ? data.proposals : []);
    } catch (failure) { if (current()) setError(operationError(failure)); }
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, []);
  if (!allowed || scope.locked) return null;
  return <section className="mb-6 rounded-lg border border-equine-cloud bg-white p-4 text-equine-ink" aria-label="Care observations to review">
    <h2 className="font-display text-2xl">Care observations to review</h2>
    <p className="text-sm">Staff sent these from their barn walk notes. Each reaches the horse's care log, its alerts and the owner's view only when you record it. Dismissing keeps it for staff, with your reason.</p>
    {error && <p role="alert">{error}</p>}
    {rows && !rows.length && <p>No care observations are waiting.</p>}
    {rows?.map(row => <Proposal key={row.id} row={row} scope={scope} onDone={load} />)}
  </section>;
}

function Proposal({ row, scope, onDone }) {
  const [checked, setChecked] = useState(false);
  // No default: "needs attention" raises an alert the owner sees, so the editor decides each time.
  const [status, setStatus] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const decide = async (action, body) => {
    if (busy) return;
    const current = scope.capture(); setBusy(true); setError("");
    try {
      await api.post(`/ai/barn-walk/proposals/${encodeURIComponent(row.id)}/${action}`, { expected_version: row.version, ...body }, scope.requestConfig);
      if (current()) onDone();
    } catch (failure) { if (current()) setError(operationError(failure)); }
    finally { if (current()) setBusy(false); }
  };
  return <article className="mt-3 border rounded p-3" aria-label={`Care observation for ${row.horse_name || "a horse"}`}>
    <p><Link to={`/horses/${encodeURIComponent(row.horse_id)}?tab=care`}><strong>{row.horse_name || "Horse"}</strong></Link></p>
    <blockquote className="my-2">{row.source_quote}</blockquote>
    <fieldset className="mt-2"><legend className="text-sm">Record it as</legend>
      <label className="mr-4"><input type="radio" name={`status-${row.id}`} value="ok" checked={status === "ok"} onChange={() => setStatus("ok")} /> Fine</label>
      <label><input type="radio" name={`status-${row.id}`} value="needs_attention" checked={status === "needs_attention"} onChange={() => setStatus("needs_attention")} /> Needs attention (raises an alert the owner sees)</label>
    </fieldset>
    <label className="flex items-start gap-2 mt-2"><input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)} />
      I reviewed this exact passage and the horse. Record it now as a daily check; the time it was seen is not known. No task is completed and no care plan or medication changes.</label>
    <button type="button" className="btn-primary mt-2" disabled={!checked || !status || busy} onClick={() => decide("record", { status, confirm_exact_item: true })}>Record on the horse's daily checks</button>
    <label className="block mt-3">Reason to dismiss<textarea className="input-field block w-full" maxLength={500} value={reason} onChange={e => setReason(e.target.value)} /></label>
    <button type="button" className="btn-secondary mt-2" disabled={reason.trim().length < 3 || busy} onClick={() => decide("dismiss", { reason: reason.trim() })}>Dismiss</button>
    {error && <p role="alert">{error}</p>}
  </article>;
}
