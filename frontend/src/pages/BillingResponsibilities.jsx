import React, { useEffect, useMemo, useState, useRef } from "react";
import { Link } from "react-router-dom";
import { api, activeBarn } from "../lib/api";
import BillingPayerChange from "../components/BillingPayerChange";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "../components/FinanceRecovery";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { useAuth } from "../context/AuthContext";

const empty = () => ({ request_id: globalThis.crypto?.randomUUID?.() || `responsibility-${Date.now()}-${Math.random().toString(36).slice(2)}`, payer_user_id: "", subject: "", source_reference: "", source_version: "", reviewed_terms: "", effective_from: new Date().toISOString().slice(0, 10), effective_through: "", issuer_review_confirmed: false });
const errorText = (err, fallback) => typeof err?.response?.data?.detail === "string" ? err.response.data.detail : fallback;
export default function BillingResponsibilities(){const {user}=useAuth();return <ResponsibilitiesWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id,user?.role])}/>;}
function ResponsibilitiesWorkspace() {
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [form, setForm] = useState(empty);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [revokeReasons, setRevokeReasons] = useState({});
  const [pendingCommand, setPendingCommand] = useState(null);
  const [recoveryEpoch, setRecoveryEpoch] = useState(0);
  const gate=useRef(false);
  const revokeForm = useMemo(() => ({ reasons: revokeReasons }), [revokeReasons]);
  const revokeEditor = useFinanceEditor({ adapter: "billing_revoke", subjectId: "responsibility-revocations", form: revokeForm,
    emptyForm: { reasons: {} }, setForm: value => setRevokeReasons(value.reasons), label: "Ending billing responsibility", retainOnSuccess: () => true,
    onLock: () => { setData(null); setForm(empty()); setPendingCommand(null);setBusy(false);gate.current=false; }, onSuccess: () => setAttempt(v => v + 1) });
  const {capture,requestConfig}=revokeEditor;
  const safeForm = useMemo(() => { const { issuer_review_confirmed, ...raw } = form; return raw; }, [form]);
  const recovery = useProtectedDraft({ adapter: "billing_responsibility", value: { form: safeForm, pendingCreate: pendingCommand }, resetToken: recoveryEpoch,
    enabled:!revokeEditor.locked,label: "Billing responsibility", onRestore: (value) => { setForm({ ...empty(), ...value.form, issuer_review_confirmed: false }); setPendingCommand(value.pendingCreate?.request_id?{request_id:value.pendingCreate.request_id,state:"unknown"}:null); },
    onLock: () => { revokeEditor.lock();setForm(empty()); setPendingCommand(null); setData(null); },
    onDiscard: () => { setForm(empty()); setPendingCommand(null); setRecoveryEpoch((n) => n + 1); }, onSubmit: () => submit() });
  const context = JSON.stringify([user?.id,activeBarn.get()||user?.barn_id||"primary",user?.role]);
  useEffect(() => {
    let mounted=true;const scopeCurrent=capture(),current=()=>mounted&&scopeCurrent();
    if(revokeEditor.locked)return undefined;
    setData(null); setError("");
    Promise.all([api.get("/billing/responsibilities",requestConfig), api.get("/billing/responsibility-candidates",requestConfig), api.get("/horses",requestConfig), api.get("/riders",requestConfig)])
      .then(([rows, candidates, horses, riders]) => {
        if (![rows, candidates, horses, riders].every((r) => Array.isArray(r.data))) throw new Error("Invalid response");
        if (current()) setData({ context, rows: rows.data, candidates: candidates.data, horses: horses.data, riders: riders.data });
      }).catch((err) => { if (current()) setError(errorText(err, "Billing responsibility setup is unavailable.")); });
    return () => { mounted = false; };
  }, [context, attempt,capture,requestConfig,revokeEditor.locked]);
  const current = data?.context === context ? data : null;
  const set = (key) => (event) => setForm((f) => ({ ...f, issuer_review_confirmed:key==="issuer_review_confirmed"?event.target.checked:false, [key]: event.target.type === "checkbox" ? event.target.checked : event.target.value }));
  const finish = async (current) => {
    await recovery.complete();if(!current())return false; setPendingCommand(null); setForm(empty()); setRecoveryEpoch((n) => n + 1); setAttempt((v) => v + 1);
    return true;
  };
  const submit = async (event) => {
    event?.preventDefault();
    if(gate.current||revokeEditor.locked||!recovery.ready)return false;
    if (!pendingCommand && (!form.issuer_review_confirmed || !form.payer_user_id || !form.source_reference.trim() || !form.source_version.trim() || form.reviewed_terms.trim().length < 20 || !form.effective_from)) {
      setError("Complete the agreement details and confirm your review before recording this responsibility."); return false;
    }
    gate.current=true;const current=capture();setBusy(true); setError("");
    const [kind, id] = form.subject.split(":");
    let submitted = false;
    try {
      if (pendingCommand) {
        const { data: receipt } = await api.get(`/billing/responsibilities/create-receipts/${encodeURIComponent(pendingCommand.request_id)}`,requestConfig);
        if(!current())return false;
        if (receipt.state === "complete" && receipt.responsibility) return await finish(current);
        setError("The recording outcome is still unknown. This check did not create another responsibility."); return false;
      }
      const { subject, ...fields } = form;
      const payload = { ...fields, effective_through: fields.effective_through || null,
        horse_id: kind === "horse" ? id : null, rider_id: kind === "rider" ? id : null };
      const reference={request_id:payload.request_id,state:"unknown"};
      setPendingCommand(reference);
      await recovery.preserve({ form: safeForm, pendingCreate: reference });
      if(!current())return false;
      submitted = true;
      await api.post("/billing/responsibilities", payload,requestConfig);
      if(!current())return false;
      return await finish(current);
    } catch (err) {
      if(!current())return false;
      if (!pendingCommand && (!submitted || (err?.response?.status >= 400 && err.response.status < 500 && ![408,409,429].includes(err.response.status)))) setPendingCommand(null);
      setError(errorText(err, !submitted && !pendingCommand ? (err.message || "Private recovery is unavailable. Nothing was recorded.") : "The save result is unknown. Your inputs are retained. Check the same saved request before making changes."));
    }
    finally {if(current()){setBusy(false);gate.current=false;}}
    return false;
  };
  const revoke = async (row) => {
    if(gate.current||revokeEditor.disabled)return;gate.current=true;const current=capture();
    const reason = revokeReasons[row.id];
    if (!reason?.trim()) {gate.current=false;return;}
    setBusy(true); setError("");
    try { await revokeEditor.execute("revoke", { target_id: row.id, payload: { version: row.version, reason: reason.trim() } }); }
    catch (err) { if(current())setError(errorText(err, "Responsibility could not be ended.")); }
    finally {if(current()){setBusy(false);gate.current=false;}}
  };
  const input = "block w-full border rounded px-3 py-2 mt-1";
  if (revokeEditor.locked) return <p>Protected billing inputs are locked. Reopen after signing in.</p>;
  return <main className="max-w-4xl mx-auto p-6">
    <h1 className="font-display text-3xl"><FeatureHomeTitle>Billing responsibilities</FeatureHomeTitle></h1>
    <Link to="/billing" className="inline-block my-3">Back to invoice management</Link>
    <p>Record a reviewed facility agreement, then the designated adult accepts it in My bills before it can be used. These responsibilities cover services billed by this facility.</p>
    {error && <div role="alert" className="my-4"><p>{error}</p>{!current && <button className="btn-secondary" onClick={() => setAttempt((v) => v + 1)}>Try again</button>}</div>}
    {!current && !error && <p role="status">Loading responsibility setup…</p>}
    {current && <>
      <RecoveryStatus recovery={recovery} />
      <form onSubmit={submit} className="grid gap-4 border rounded-xl p-5 my-6">
        <fieldset disabled={busy || Boolean(pendingCommand) || !recovery.ready} className="grid gap-4">
        <h2 className="font-display text-2xl">New responsibility</h2>
        <label>Adult payer<select className={input} value={form.payer_user_id} onChange={set("payer_user_id")} required><option value="">Choose a verified adult…</option>{current.candidates.map((p) => <option key={p.id} value={p.id}>{p.full_name || p.id} · {p.role}</option>)}</select></label>
        <label>Services for<select className={input} value={form.subject} onChange={set("subject")}><option value="">The payer&apos;s own services</option>{current.horses.map((h) => <option key={`horse:${h.id}`} value={`horse:${h.id}`}>Horse: {h.name || h.id}</option>)}{current.riders.map((r) => <option key={`rider:${r.id}`} value={`rider:${r.id}`}>Rider: {r.full_name || r.name || r.id}</option>)}</select></label>
        <label>Source agreement or evidence reference<input className={input} value={form.source_reference} onChange={set("source_reference")} required minLength={3} maxLength={500} /></label>
        <label>Source version<input className={input} value={form.source_version} onChange={set("source_version")} required maxLength={100} /></label>
        <label>Reviewed services and financial responsibility<textarea className={input} value={form.reviewed_terms} onChange={set("reviewed_terms")} required minLength={20} maxLength={6000} rows={5} /></label>
        <label>Effective from<input className={input} type="date" value={form.effective_from} onChange={set("effective_from")} required /></label>
        <label>Effective through (optional)<input className={input} type="date" value={form.effective_through} onChange={set("effective_through")} /></label>
        <label><input type="checkbox" checked={form.issuer_review_confirmed} onChange={set("issuer_review_confirmed")} required /> I reviewed the source agreement and confirmed the listed payer, services, terms and dates.</label>
        </fieldset>
        <button className="btn-primary" disabled={busy||!recovery.ready}>{busy ? "Saving…" : pendingCommand ? "Check the saved request" : "Record for payer review"}</button>
      </form>
      <BillingPayerChange rows={current.rows} context={context} />
      <h2 className="font-display text-2xl">Recorded responsibilities</h2>
      <FinanceRecovery editor={revokeEditor} />
      {current.rows.length === 0 && <p className="my-3">No recorded responsibilities.</p>}
      {current.rows.map((row) => <article key={row.id} className="border rounded-xl p-4 mt-3"><h3>{current.candidates.find((p) => p.id === row.payer_user_id)?.full_name || row.payer_user_id} · {row.status}</h3><p className="whitespace-pre-wrap my-2">{row.reviewed_terms}</p><p>{row.effective_from}{row.effective_through ? ` to ${row.effective_through}` : " onward"} · Agreement {row.source_reference} ({row.source_version})</p>{["pending", "active"].includes(row.status) && <div className="mt-3"><label>Reason for ending responsibility<input className={input} value={revokeReasons[row.id] || ""} disabled={busy||revokeEditor.disabled} onChange={(e) => setRevokeReasons((v) => ({ ...v, [row.id]: e.target.value }))} /></label><button className="btn-secondary mt-3" disabled={busy || revokeEditor.disabled || (revokeReasons[row.id] || "").trim().length < 3} onClick={() => revoke(row)}>End responsibility</button></div>}</article>)}
    </>}
  </main>;
}
