import CarePlanSnapshot from "./CarePlanSnapshot";
import React, { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { operationError, useOperationalContext } from "../hooks/useOperationalRecovery";
import useRegisteredEditor from "../hooks/useRegisteredEditor";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import WithdrawAction from "./WithdrawAction";

const SCHEMA = "ai-care-handoff:v1";
const kindLabel = item => item.kind === "feed_completed" ? "Feeding reported complete" : item.kind === "observation" ? "Observation only" : "Separate care workflow required";

export default function CareHandoffPanel({ job }) {
  const { user } = useAuth() || {};
  if (job?.source_type !== "voice_transcript" || !["admin", "barn_manager", "trainer", "groom"].includes(user?.role)) return null;
  return <Workspace key={JSON.stringify([user.id, activeBarn.get() || user.barn_id, user.role, job.id, job.output_version])} job={job} />;
}

function Workspace({ job }) {
  const [view, setView] = useState(null);
  const [horses, setHorses] = useState([]);
  const [restored, setRestored] = useState([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const scope = useOperationalContext(() => { setView(null); setHorses([]); setRestored([]); setError(""); });
  const load = async () => {
    if (scope.locked || busy) return;
    const current = scope.capture(); setBusy(true); setError("");
    try {
      const [draft, options] = await Promise.all([api.get(`/ai/care-handoffs/${encodeURIComponent(job.id)}`, scope.requestConfig), api.get("/horses", scope.requestConfig)]);
      if (!current()) return;
      setView(draft.data); setHorses(Array.isArray(options.data) ? options.data : []);
    } catch (failure) { if (current()) setError(operationError(failure)); }
    finally { if (current()) setBusy(false); }
  };
  // Discovery restores only currently authorized subject identifiers. Keys and
  // private fields are released by the existing protected editor afterward.
  useEffect(() => {
    let active = true; const current = scope.capture();
    (async () => {
      const rows = []; let after;
      do {
        const response = await api.get("/recovery-drafts", { ...scope.requestConfig, params: { adapter: "ai_care_handoff", ...(after ? { after } : {}) } });
        if (!active || !current()) return;
        rows.push(...(response.data.drafts || []).filter(d => d.record_id?.startsWith(`${job.id}~`)));
        after = response.data.has_more ? response.data.next_after : null;
      } while (after);
      if (rows.length) { setRestored(rows); await load(); }
    })().catch(() => { /* Explicit review can still load; no domain action runs. */ });
    return () => { active = false; };
    // Identity changes remount this workspace, sealing earlier responses.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  if (scope.locked) return <p>Care review is locked. Reopen it in your current account.</p>;
  return <section className="my-4 rounded-lg border border-equine-cloud bg-equine-surface p-3 text-equine-ink" aria-label="Review care items">
    <h3 className="font-semibold">Record Reported Care</h3>
    <p className="text-sm">Review each transcript passage and select its horse. A feeding report records feeding only; an observation never completes a task. Medication requires its separate qualified workflow.</p>
    <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={load}>Review care items</button>
    {error && <p role="alert">{error}</p>}
    {view && !view.candidates?.length && <p>No care candidates were extracted. Use the horse’s Care Ledger to record care manually.</p>}
    {view?.candidates?.map(item => <Candidate key={item.candidate_id} jobId={job.id} item={item} horses={horses}
      retained={restored.filter(d => d.record_id === `${job.id}~${item.candidate_id}`)} />)}
  </section>;
}

function Candidate({ jobId, item, horses, retained }) {
  const [horseId, setHorseId] = useState("");
  const restoreSubjects = [...new Set(retained.map(d => d.subject_id))];
  return <article className="mt-3 border rounded p-3" aria-label={kindLabel(item)}>
    <h4 className="font-semibold">{kindLabel(item)}</h4><blockquote className="my-2">{item.source_quote}</blockquote>
    <p className="text-sm">Suggested name: {item.horse_name || "Not identified"}. Confirm the horse yourself.</p>
    {item.kind === "unsupported" ? <p>This item cannot be recorded through the care handoff.</p> : <>
      {restoreSubjects.map(id => <ItemEditor key={`retained:${id}`} jobId={jobId} item={item} horseId={id} />)}
      {!horseId && !restoreSubjects.length && <label className="block mt-2">Horse for this item<select aria-label={`Horse for ${item.source_quote}`} value="" onChange={e => setHorseId(e.target.value)} className="input-field block w-full">
        <option value="">Select a horse</option>{horses.map(h => <option key={h.id} value={h.id}>{h.name}</option>)}
      </select></label>}
      {horseId && <ItemEditor key={horseId} jobId={jobId} item={item} horseId={horseId} onChangeHorse={() => setHorseId("")} />}
    </>}
  </article>;
}

function ItemEditor({ jobId, item, horseId, onChangeHorse }) {
  const [form, setForm] = useState({ reviewedOutputVersion: "" });
  const [baseVersion, setBaseVersion] = useState("");
  const [preview, setPreview] = useState(null);
  const [consent, setConsent] = useState(false);
  const [receipt, setReceipt] = useState(null);
  const [reading, setReading] = useState(false);
  const readGate = useRef(false);
  const editor = useRegisteredEditor({ adapter: "ai_care_handoff", subjectId: horseId, recordId: `${jobId}~${item.candidate_id}`, sourceVersion: SCHEMA,
    form, setForm, emptyForm: { reviewedOutputVersion: "" }, baseVersion, setBaseVersion, label: "Care item review",
    onRestore: () => { setConsent(false); setPreview(null); }, onLock: () => { setConsent(false); setPreview(null); setReceipt(null); },
    onSuccess: result => { setConsent(false); setReceipt(result); setPreview(null); } });
  const review = async () => {
    if (editor.locked || editor.pending || readGate.current) return;
    readGate.current = true; setReading(true); setConsent(false); const current = editor.capture();
    try {
      const r = await api.get(`/ai/care-handoffs/${encodeURIComponent(jobId)}/${encodeURIComponent(item.candidate_id)}/${encodeURIComponent(horseId)}`, editor.requestConfig);
      if (!current()) return;
      setPreview(r.data); setBaseVersion(r.data.source_version); setForm({ reviewedOutputVersion: r.data.output_version }); editor.setError("");
    } catch (error) { if (current()) { setPreview(null); editor.setError(operationError(error)); } }
    finally { readGate.current = false; if (current()) setReading(false); }
  };
  if (editor.locked) return <p>Care review is locked. Reopen it in your current account.</p>;
  return <div className="mt-2">
    <RecoveryStatus recovery={editor.recovery} />
    {editor.error && <p role="alert">{editor.error}</p>}
    {editor.pending ? <div className="flex flex-wrap gap-2"><button type="button" className="btn-secondary" disabled={editor.busy} onClick={editor.check}>Check saved care action</button><WithdrawAction editor={editor} /></div> : <>
      {!receipt && <button type="button" className="btn-secondary" disabled={reading || editor.disabled} onClick={review}>Review current care information</button>}
      {onChangeHorse && !receipt && <button type="button" className="btn-secondary ml-2" disabled={editor.busy || reading} onClick={() => editor.guardLeave(onChangeHorse)}>Change horse</button>}
    </>}
    {receipt && <p role="status">Care report recorded now; actual care time was not inferred. <Link to={`/horses/${encodeURIComponent(horseId)}?tab=care`}>Open the horse’s Care Ledger</Link></p>}
    {preview && !editor.pending && <div className="mt-3 space-y-2">
      <p><strong>{preview.horse.name}</strong>: {kindLabel(preview.candidate)}</p><blockquote>{preview.candidate.source_quote}</blockquote>
      <details><summary>Current planned care — not a completion record</summary><CarePlanSnapshot plan={preview.planned} /></details>
      {preview.already_recorded ? <p role="status">This candidate already has a saved care record. Do not record it again.</p> : <>
        <label className="flex items-start gap-2"><input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} />I reviewed this exact passage, the selected horse and current instructions. Record this report now; the actual care time is unspecified. No medication administration or task completion.</label>
        <button type="button" className="btn-primary" disabled={!consent || editor.disabled || reading || form.reviewedOutputVersion !== preview.output_version || baseVersion !== preview.source_version}
          onClick={() => { setConsent(false); editor.execute("record", { expected_output_version: preview.output_version, confirm_exact_item: true }); }}>
          {item.kind === "feed_completed" ? "Record this feeding" : "Record this observation"}
        </button>
      </>}
    </div>}
  </div>;
}
