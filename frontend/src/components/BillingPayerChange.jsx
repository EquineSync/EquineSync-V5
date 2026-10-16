import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";

const empty = () => ({ source_assignment_id: "", target_assignment_id: "", effective_date: new Date().toISOString().slice(0, 10), items: [], periods: {} });
const message = (err, fallback) => typeof err?.response?.data?.detail === "string" ? err.response.data.detail : fallback;
const itemKey = (item) => `${item.kind}:${item.id}:${item.period || ""}`;
export default function BillingPayerChange({ rows, context, onComplete }) {
  const [form, setForm] = useState(empty);
  const [candidates, setCandidates] = useState([]);
  const [candidateStatus, setCandidateStatus] = useState("idle");
  const [candidateAttempt, setCandidateAttempt] = useState(0);
  const periods = form.periods || {};
  const [preview, setPreview] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [pendingApply, setPendingApply] = useState(null);
  const [receipt, setReceipt] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const activeContext = useRef(context); activeContext.current = context;
  const value = useMemo(() => ({ form, pendingApply }), [form, pendingApply]);
  const recovery = useProtectedDraft({ adapter: "billing_payer_change", value, resetToken: epoch, label: "Future payer change",
    onRestore: (saved) => { setForm({ ...empty(), ...saved.form }); setPendingApply(saved.pendingApply || null); setPreview(null); setConfirmed(false); },
    onLock: () => { setForm(empty()); setPendingApply(null); setPreview(null); setConfirmed(false); setCandidates([]); setReceipt(null); },
    onDiscard: () => { setForm(empty()); setPreview(null); setConfirmed(false); setEpoch((v) => v + 1); },
    onSubmit: () => apply() });
  const activeRows = rows.filter((r) => r.status === "active" && r.accepted_version === r.version);
  useEffect(() => {
    let live = true;
    setCandidates([]); setPreview(null); setConfirmed(false); setCandidateStatus(form.source_assignment_id ? "loading" : "idle");
    if (form.source_assignment_id) api.get(`/billing/payer-change-candidates/${encodeURIComponent(form.source_assignment_id)}`)
      .then(({ data }) => { if (live) { if (!Array.isArray(data.items)) throw new Error("Invalid affected-item response"); setCandidates(data.items); setCandidateStatus("ready"); } })
      .catch((err) => { if (live) { setCandidateStatus("error"); setError(message(err, "The affected items could not be loaded.")); } });
    return () => { live = false; };
  }, [form.source_assignment_id, context, candidateAttempt]);
  const edit = (patch) => { setForm((v) => ({ ...v, ...patch })); setPreview(null); setConfirmed(false); setReceipt(null); setError(""); };
  const select = (item) => {
    const candidate = { kind: item.kind, id: item.id, ...(item.kind === "recurring_period" ? { period: periods[item.id] } : {}) };
    if (item.kind === "recurring_period" && !candidate.period) return;
    const key = itemKey(candidate);
    edit({ items: form.items.some((i) => itemKey(i) === key) ? form.items.filter((i) => itemKey(i) !== key) : [...form.items, candidate] });
  };
  const makePreview = async (event) => {
    event.preventDefault(); setBusy(true); setError(""); setReceipt(null);
    const captured = context;
    try {
      const source = rows.find((r) => r.id === form.source_assignment_id);
      const target = rows.find((r) => r.id === form.target_assignment_id);
      if (!source || !target || !form.items.length) throw new Error("Select both accepted responsibilities and at least one affected item.");
      await recovery.preserve(value);
      if (activeContext.current !== captured) return;
      const { periods: monthInputs, ...commandForm } = form;
      const { data } = await api.post("/billing/payer-changes/preview", { ...commandForm, source_assignment_version: source.version, target_assignment_version: target.version });
      if (activeContext.current === captured) { setPreview(data); setConfirmed(false); }
    } catch (err) { if (activeContext.current === captured) setError(message(err, err.message || "The preview could not be prepared.")); }
    finally { if (activeContext.current === captured) setBusy(false); }
  };
  const apply = async () => {
    if (!pendingApply && (!preview || !confirmed)) { setError("Review the affected-item preview and confirm before applying."); return false; }
    setBusy(true); setError(""); const captured = context;
    const command = pendingApply || { preview_id: preview.preview_id };
    let submitted = false;
    try {
      if (!pendingApply) { await recovery.preserve({ form, pendingApply: command }); if (activeContext.current !== captured) return false; setPendingApply(command); submitted = true; }
      const response = pendingApply ? await api.get(`/billing/payer-changes/${command.preview_id}/receipt`) : await api.post(`/billing/payer-changes/${command.preview_id}/apply`, { confirm_reviewed_preview: true });
      if (activeContext.current !== captured) return false;
      if (!["complete", "partial", "not_applied"].includes(response.data?.status)) { setError("This change is still processing or needs reconciliation. Check its saved receipt; do not submit a second change."); return false; }
      await recovery.complete(); setPendingApply(null); setReceipt(response.data); setForm(empty()); setPreview(null); setConfirmed(false); setEpoch((v) => v + 1); onComplete?.(); return true;
    } catch (err) {
      if (activeContext.current === captured) {
        if (submitted && err?.response?.status >= 400 && err.response.status < 500 && ![408,429].includes(err.response.status)) {
          // Validation/stale errors precede the server claim and mutations.
          setPendingApply(null); setPreview(null); setConfirmed(false);
          await recovery.preserve({ form, pendingApply: null }).catch(() => {});
        }
        setError(message(err, submitted || pendingApply ? "The change outcome is unknown. Check the saved receipt before another change." : (err.message || "Private recovery is unavailable. No change was submitted.")));
      }
    } finally { if (activeContext.current === captured) setBusy(false); }
    return false;
  };
  const style = "block w-full border rounded px-3 py-2 mt-1";
  return <section className="border rounded-xl p-5 my-6" aria-labelledby="payer-change-title">
    <h2 id="payer-change-title" className="font-display text-2xl">Change payer for selected future services</h2>
    <p className="my-2">Choose a separately accepted responsibility for the same horse or rider. Only selected drafts and monthly periods change. Issued bills, payment receipts and historical access stay unchanged.</p>
    <RecoveryStatus recovery={recovery} />
    {error && <p role="alert">{error}</p>}
    {receipt && <div role="status"><p>{receipt.status === "complete" ? "Selected payer changes applied." : "Some selected items were not applied. Review the results before preparing a new preview."}</p><ul>{receipt.outcomes?.map((item) => <li key={itemKey(item)}>{item.id}{item.period ? ` · ${item.period}` : ""}: {item.status}{item.reason ? ` — ${item.reason}` : ""}</li>)}</ul></div>}
    <form onSubmit={makePreview}>
      <fieldset disabled={busy || Boolean(pendingApply)} className="grid gap-4 my-4">
        <label>Current responsibility<select className={style} value={form.source_assignment_id} onChange={(e) => edit({ source_assignment_id: e.target.value, target_assignment_id: "", items: [], periods: {} })} required><option value="">Choose the current accepted payer…</option>{activeRows.map((r) => <option value={r.id} key={r.id}>{r.payer_name || r.payer_user_id} · {r.subject_name} · {r.source_reference}</option>)}</select></label>
        <label>Replacement responsibility<select className={style} value={form.target_assignment_id} onChange={(e) => edit({ target_assignment_id: e.target.value })} required><option value="">Choose a separately accepted payer…</option>{activeRows.filter((r) => r.id !== form.source_assignment_id).map((r) => <option value={r.id} key={r.id}>{r.payer_name || r.payer_user_id} · {r.subject_name} · {r.source_reference}</option>)}</select></label>
        <label>Change effective date<input className={style} type="date" value={form.effective_date} onChange={(e) => edit({ effective_date: e.target.value })} required /></label>
        <div><h3 className="font-medium">Choose affected drafts and periods</h3>{candidateStatus === "loading" && <p role="status">Loading affected items…</p>}{candidateStatus === "error" && <button type="button" className="btn-secondary" onClick={() => { setError(""); setCandidateAttempt((v) => v + 1); }}>Retry affected items</button>}{candidateStatus === "ready" && candidates.length === 0 && <p>No eligible drafts or recurring charges were found for this responsibility.</p>}{candidates.map((item) => <div key={`${item.kind}:${item.id}`} className="border rounded p-3 my-2"><p>{item.label}{item.service_date ? ` · ${item.service_date}` : ""}</p>{item.kind === "draft_invoice" ? <label><input type="checkbox" checked={form.items.some((i) => itemKey(i) === itemKey(item))} onChange={() => select(item)} /> Include this unissued draft</label> : <>{item.default_assignment === false && <p>This payer is assigned to: {(item.assigned_periods || []).join(", ")}</p>}<label>Billing month for {item.label}<input className={style} type="month" value={periods[item.id] || ""} onChange={(e) => edit({ periods: { ...periods, [item.id]: e.target.value } })} /></label><button type="button" className="btn-secondary mt-2" disabled={!periods[item.id]} onClick={() => select(item)}>Select or remove this month</button></>}</div>)}</div>
        {form.items.length > 0 && <ul aria-label="Selected affected items">{form.items.map((item) => <li key={itemKey(item)}>{candidates.find((r) => r.id === item.id)?.label || item.id}{item.period ? ` · ${item.period}` : ""} <button type="button" onClick={() => edit({ items: form.items.filter((i) => itemKey(i) !== itemKey(item)) })}>Remove</button></li>)}</ul>}
        <button className="btn-secondary" disabled={!form.items.length}>Preview exact changes</button>
      </fieldset>
    </form>
    {preview && <div className="border rounded p-4"><h3 className="font-medium">Review affected items</h3><p>Effective {preview.effective_date}</p><ul>{preview.items?.map((item) => <li key={itemKey(item)}>{item.label} · {item.service_date}: {item.from_payer} → {item.to_payer}</li>)}</ul><p>{preview.scope}</p><p>{preview.history_access}</p><label><input type="checkbox" checked={confirmed} disabled={busy || Boolean(pendingApply)} onChange={(e) => setConfirmed(e.target.checked)} /> I reviewed these specific changes.</label></div>}
    {(preview || pendingApply) && <button className="btn-primary mt-3" disabled={busy || (!pendingApply && !confirmed)} onClick={apply}>{busy ? "Checking…" : pendingApply ? "Check payer change receipt" : "Apply reviewed payer changes"}</button>}
  </section>;
}
