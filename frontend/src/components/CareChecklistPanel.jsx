import React, { useId, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";

const SCHEMA = "care-checklist:v1";
const requestId = () => globalThis.crypto?.randomUUID?.() || `care-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const empty = () => ({ sourceIds: [], sourceVersion: "", photoJobId: "", photoVersion: "", suppliedDetails: "", pendingCreate: null, jobId: "" });
const ready = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job?.status);
const when = (value) => value ? new Date(value).toLocaleString() : "Date not recorded — verify current instructions";

function Source({ source }) {
  return <div className="border rounded p-2 my-2"><strong>{source.label}</strong><p>{when(source.as_of)}</p>
    <pre className="whitespace-pre-wrap break-words text-sm">{JSON.stringify(source.values, null, 2)}</pre></div>;
}

// FF-08-R007 (#1700, the lead's ruling (c)): with the switch on the model only points. The screen says the app's own
// sentence for each kind the server checked, beside the barn's own words; it shows nothing the model wrote.
const SAYS = new Map([["conflict", "These two instructions may conflict."], ["unclear", "This instruction may be unclear:"],
  ["missing_detail", "A detail may be missing here:"]]);

// The app's own label for each recorded field a span can name (lead, #1700, 28 Nov 17:40Z): a field is labelled from
// this table, keyed by the value the server checked, never from the string itself; one it doesn't list has no label.
const FIELD_LABELS = new Map([
  ["text", "Instruction"],
  ["amount_unit", "Amount unit"], ["grain_feed_type", "Grain or feed type"], ["horse_preferences", "Horse preferences"],
  ["prep_instructions", "Preparation instructions"], ["schedule", "Schedule"], ["sensitivities", "Sensitivities"],
  ["staff_only_warnings", "Staff-only warnings"],
  ["access_type", "Access type"], ["allergy_restriction_notes", "Allergy and restriction notes"],
  ["exception_notes", "Exception notes"], ["hay_type", "Hay type"], ["quantity_per_feeding", "Quantity per feeding"],
  ["quantity_unit", "Quantity unit"], ["source_location", "Source location"],
  ["avoid", "Avoid"], ["buddies", "Buddies"], ["catching_notes", "Catching notes"], ["grass_restrictions", "Grass restrictions"],
  ["injury_risk_notes", "Injury risk notes"], ["pasture_paddock_assignment", "Pasture or paddock"],
  ["required_apparel", "Required apparel"], ["turnout_group", "Turnout group"], ["weather_rules", "Weather rules"],
  ["clipping_notes", "Clipping notes"], ["farrier_behavior", "Farrier behavior"],
  ["grooming_sensitivities", "Grooming sensitivities"], ["injection_behavior", "Injection behavior"],
  ["known_risks", "Known risks"], ["required_staff_experience_level", "Required staff experience"],
  ["tacking_preferences", "Tacking preferences"], ["trailer_loading_notes", "Trailer loading notes"],
  ["vet_behavior", "Vet behavior"],
]);

function Marked({ source, span }) {
  const values = source?.values;
  const text = values && Object.prototype.hasOwnProperty.call(values, span.field) ? values[span.field] : null;
  if (typeof text !== "string") return null;
  const chars = Array.from(text);   // offsets count characters (code points), as the server's do
  if (!Number.isInteger(span.start) || !Number.isInteger(span.end) || span.start < 0 || span.start >= span.end || span.end > chars.length) return null;
  const part = chars.slice(span.start, span.end).join("");
  const label = FIELD_LABELS.get(span.field);
  return <p>{label && `${label}: `}{chars.slice(0, span.start).join("")}<mark>{part}</mark>{chars.slice(span.end).join("")} <span>(The part marked: “{part}”.)</span></p>;
}

function Finding({ finding }) {
  if (!SAYS.has(finding?.kind) || !Array.isArray(finding.sources)) return null;
  return <div className="border rounded p-2"><p>{SAYS.get(finding.kind)}</p>
    {finding.sources.map(source => <div key={source.id}>{finding.span?.source_id === source.id && <Marked source={source} span={finding.span} />}<Source source={source} /></div>)}</div>;
}

function Pointed({ proposal }) {
  const items = Array.isArray(proposal?.items) ? proposal.items : [];
  const findings = Array.isArray(proposal?.findings) ? proposal.findings : [];
  return <>
    {items.map((item, i) => <div key={i} className="border rounded p-2"><p>Preparation item {i + 1}: review these instructions before preparation; administration and completion are separate.</p>{(item.sources || []).map(source => <Source key={source.id} source={source} />)}</div>)}
    {findings.map((finding, i) => <Finding key={i} finding={finding} />)}
    {proposal?.findings_not_shown === true && <p>Some AI findings could not be checked and are not shown.</p>}
  </>;
}

export default function CareChecklistPanel({ horseId }) {
  const { user } = useAuth() || {};
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  if (!user?.id || !["admin", "barn_manager"].includes(user.role) || !horseId) return null;
  return <Workspace key={JSON.stringify([user.id, barn, user.role, horseId])} horseId={horseId} />;
}

function Workspace({ horseId }) {
  const root = `/ai/care-checklists/${encodeURIComponent(horseId)}`;
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState(empty);
  const raw = useRef(value);
  const put = (next) => { raw.current = next; setValue(next); };
  const [sources, setSources] = useState(null);
  const [photos, setPhotos] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [selected, setSelected] = useState("");
  const [epoch, setEpoch] = useState(0);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const gate = useRef(false);
  const scope = useOperationalContext(() => { setSources(null); setPhotos([]); setJobs([]); setSelected(""); put(empty()); });
  const recovery = useProtectedDraft({ adapter: "ai_care_intake", subjectId: horseId, recordId: "new", sourceVersion: SCHEMA,
    enabled: open && !scope.locked, resetToken: epoch, value, label: "Private care checklist preparation",
    onRestore: (saved) => { put({ ...empty(), ...saved }); setSelected(""); setSources(null); setMessage("Private input restored. Reload current sources and reopen the proposal before reviewing."); },
    onSubmit: async () => false, onLock: scope.lock,
    onDiscard: () => { put(empty()); setSelected(""); setEpoch(n => n + 1); },
  });
  const run = async (fn) => {
    if (gate.current || scope.locked) return;
    gate.current = true; setBusy(true); const current = scope.capture();
    try { await fn(current); }
    catch (error) {
      if (current()) {
        if ([401, 403, 404].includes(error?.response?.status)) scope.lock();
        else setMessage("The result is unavailable. Retain any pending request and check its receipt; do not submit a replacement.");
      }
    } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const refresh = () => run(async (current) => {
    const context = await api.get(`${root}/context`, scope.requestConfig);
    if (!current()) return;
    if (context.data?.horse_id !== horseId || !Array.isArray(context.data.sources)) throw new Error("Context mismatch");
    const photoResponse = await api.get(`${root}/photos`, scope.requestConfig);
    if (!current()) return;
    const recent = await api.get(`${root}/jobs`, scope.requestConfig);
    if (!current()) return;
    setSources(context.data); setPhotos(photoResponse.data.photos || []); setJobs(recent.data.jobs || []);
    setMessage(raw.current.sourceVersion && raw.current.sourceVersion !== context.data.source_version ? "Recorded instructions changed. Your input remains; explicitly choose the current sources before generating." : "Current source choices loaded.");
  });
  const accept = async (data, attempt, current) => {
    if (data?.request_id !== attempt.body.request_id || !data?.job?.id || data?.original?.horse_context?.id !== horseId) throw new Error("Receipt mismatch");
    if (!ready(data.job)) { setMessage("Generation is unresolved or failed. The original request remains held; check its receipt or use ordinary Care manually."); return; }
    const next = { ...raw.current, jobId: data.job.id, pendingCreate: null };
    await recovery.preserve(next);
    if (!current()) return;
    put(next); setSelected(data.job.id); setMessage("Private proposal ready. Review its sources and required clarifications.");
  };
  const check = () => run(async (current) => {
    const attempt = raw.current.pendingCreate;
    if (!attempt) return;
    const { data } = await api.get(`${root}/create-receipts/${encodeURIComponent(attempt.body.request_id)}`, scope.requestConfig);
    if (current()) await accept(data, attempt, current);
  });
  const prepare = () => run(async (current) => {
    if (!recovery.ready || raw.current.pendingCreate || raw.current.jobId || !sources?.configured || raw.current.sourceVersion !== sources.source_version || !raw.current.sourceIds.length) return;
    const body = { request_id: requestId(), source_version: sources.source_version, source_ids: raw.current.sourceIds,
      photo_job_id: raw.current.photoJobId || null, photo_output_version: raw.current.photoVersion || null, supplied_details: raw.current.suppliedDetails };
    const pending = { body }; const next = { ...raw.current, pendingCreate: pending };
    await recovery.preserve(next); if (!current()) return;
    put(next);
    const response = await api.post(`${root}/prepare`, body, scope.requestConfig);
    if (!current()) return;
    if (response.data?.request_id !== body.request_id || !response.data?.job?.id) throw new Error("Receipt mismatch");
    const { data } = await api.get(`${root}/create-receipts/${encodeURIComponent(body.request_id)}`, scope.requestConfig);
    if (current()) await accept(data, pending, current);
  });
  const another = () => run(async (current) => {
    if (raw.current.pendingCreate || !raw.current.jobId) return;
    if (!await recovery.complete() || !current()) return;
    put(empty()); setSelected(""); setSources(null); setEpoch(n => n + 1); setMessage("The previous proposal remains in your private history. Load current sources for another checklist.");
  });
  if (scope.locked) return <p role="status">Private care preparation is unavailable. Reopen Care to check your current access.</p>;
  const disabled = busy || !recovery.ready || Boolean(value.pendingCreate) || Boolean(value.jobId);
  return <section className="mt-6 border rounded p-4" aria-label="AI care checklist preparation">
    <h3 className="font-semibold">AI Care Checklist</h3>
    <p>Private preparation only. Review changes with the authorized care owner. This does not change a care plan, assign work, administer feed or medication, or record care as performed.</p>
    <p>Notes typed into these care sources, and any details you add below, are sent to the AI provider exactly as written. The AI may quote them, but it never adds an amount.</p>
    {!open ? <button type="button" className="btn-secondary" onClick={() => setOpen(true)}>Open Private Checklist Preparation</button> : <>
      <RecoveryStatus recovery={recovery} />
      <p role="status">{message}</p>
      <button type="button" className="btn-secondary" disabled={busy} onClick={refresh}>Load Current Care Sources</button>
      <p>Optional photo: first choose “Care photo evidence — observations only” in <a className="underline" href="/ai-automation">AI Assistant</a>, upload the photo and extract it once. Return here and load sources to select that retained extraction. A photo does not identify this horse automatically.</p>
      {sources && <><h4>{sources.horse_name}: separate recorded instructions</h4>
        {!sources.configured && <p role="status">AI extraction is not configured. Ordinary Care remains available.</p>}
        <fieldset disabled={disabled}>
          {sources.sources.map(source => <label key={source.id} className="block"><input type="checkbox" checked={value.sourceIds.includes(source.id)} onChange={e => put({ ...raw.current, sourceVersion: sources.source_version, sourceIds: e.target.checked ? [...raw.current.sourceIds, source.id] : raw.current.sourceIds.filter(id => id !== source.id) })} /> Select {source.label}<Source source={source} /></label>)}
          <label>Photo extraction<select aria-label="Photo extraction" value={value.photoJobId} onChange={e => { const photo = photos.find(p => p.id === e.target.value); put({ ...raw.current, photoJobId: photo?.id || "", photoVersion: photo?.output_version || "" }); }}><option value="">No photo selected</option>{photos.map((p, i) => <option key={p.id} value={p.id}>Photo extraction {i + 1} — {when(p.created_at)}</option>)}</select></label>
          <label className="block">Additional authorized details<textarea value={value.suppliedDetails} maxLength={3000} onChange={e => put({ ...raw.current, suppliedDetails: e.target.value })} /></label>
        </fieldset>
        <button type="button" className="btn-primary" disabled={disabled || !sources.configured || !value.sourceIds.length || value.sourceVersion !== sources.source_version} onClick={prepare}>Generate Private Checklist Proposal</button>
      </>}
      {value.pendingCreate && <button type="button" className="btn-secondary" disabled={busy || !recovery.ready} onClick={check}>Check Original Generation Receipt</button>}
      {value.jobId && <><button type="button" className="btn-secondary" onClick={() => setSelected(value.jobId)} disabled={busy}>Reopen Current Proposal</button><button type="button" className="btn-secondary" onClick={another} disabled={busy || Boolean(value.pendingCreate) || !recovery.ready}>Start Another Checklist</button></>}
      {jobs.length > 0 && <div><h4>Recent Private Proposals</h4>{jobs.map((job, i) => <button className="block underline" type="button" key={job.id} disabled={busy || Boolean(value.pendingCreate)} onClick={() => setSelected(job.id)}>Open Checklist {i + 1} — {when(job.created_at)}</button>)}</div>}
      {selected && <ReviewProposal key={selected} root={root} horseId={horseId} jobId={selected} onLock={scope.lock} />}
    </>}
  </section>;
}

function ReviewProposal({ root, horseId, jobId, onLock }) {
  const notSourcesId = useId();   // one per proposal, so two on a page never share a heading id
  const [view, setView] = useState(null);
  const [raw, setRaw] = useState({ clarifications: {}, pendingConfirmation: null });
  const value = useRef(raw); value.current = raw;
  const [confirmed, setConfirmed] = useState(false);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false); const gate = useRef(false);
  const scope = useOperationalContext(() => { setView(null); setRaw({ clarifications: {}, pendingConfirmation: null }); setConfirmed(false); onLock(); });
  const recovery = useProtectedDraft({ adapter: "ai_care_review", subjectId: horseId, recordId: jobId, sourceVersion: SCHEMA,
    enabled: !scope.locked, value: raw, label: "Private care checklist review", onSubmit: async () => false,
    onRestore: saved => { setRaw(saved); setView(null); setConfirmed(false); }, onLock: scope.lock,
    onDiscard: () => { setRaw({ clarifications: {}, pendingConfirmation: null }); setConfirmed(false); },
  });
  const run = async (fn) => {
    if (gate.current || scope.locked) return;
    gate.current = true; setBusy(true); const current = scope.capture();
    try { await fn(current); }
    catch (error) { if (current()) { if ([401, 403, 404].includes(error?.response?.status)) scope.lock(); else setMessage("The original result is unavailable. Retain this request and use its receipt check; no automatic retry."); } }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const reload = () => run(async (current) => {
    const { data } = await api.get(`${root}/jobs/${encodeURIComponent(jobId)}`, scope.requestConfig);
    if (!current()) return;
    if (data?.job?.id !== jobId || data?.original?.horse_context?.id !== horseId || data.effect !== "private_review_only") throw new Error("Wrong proposal");
    setView(data); setConfirmed(false);
    setMessage(data.review_receipt?.message || "Review each original source and proposal. Restored input does not restore confirmation.");
  });
  const applyReceipt = async (data, body, current) => {
    const receipt = data?.receipt;
    if (receipt?.job_id !== jobId || receipt?.request_id !== body.request_id || receipt?.output_version !== body.expected_output_version || !["completed", "rejected"].includes(receipt?.state) || receipt.effect !== "private_review_only") throw new Error("Unresolved receipt");
    const next = { ...value.current, pendingConfirmation: null };
    await recovery.preserve(next); if (!current()) return;
    setRaw(next); setConfirmed(false); setView(null); setMessage(receipt.message);
  };
  const submit = () => run(async (current) => {
    if (!eligible || !confirmed) return;
    const body = { request_id: requestId(), expected_output_version: view.job.output_version, source_version: view.original.source_version,
      clarifications: Object.fromEntries(view.required_clarifications.map(item => [item.id, value.current.clarifications[item.id]])), confirm_private_review: true };
    const next = { ...value.current, pendingConfirmation: { body } }; await recovery.preserve(next); if (!current()) return;
    setRaw(next); value.current = next;
    const { data } = await api.post(`${root}/jobs/${encodeURIComponent(jobId)}/review`, body, scope.requestConfig);
    if (current()) await applyReceipt(data, body, current);
  });
  const check = () => run(async (current) => {
    const body = value.current.pendingConfirmation?.body; if (!body) return;
    const { data } = await api.get(`${root}/jobs/${encodeURIComponent(jobId)}/reviews/${encodeURIComponent(body.request_id)}`, scope.requestConfig);
    if (current()) await applyReceipt(data, body, current);
  });
  const points = view?.model_text_shown === false;   // FF-08-R007 (c): the server says the model only pointed
  const eligible = !busy && recovery.ready && !raw.pendingConfirmation && view?.source_current && ready(view.job) && view.proposal?.source_references_valid && view.proposal.items?.length > 0 && !view.review_receipt && (view.required_clarifications || []).every(item => (raw.clarifications[item.id] || "").trim().length >= 10);
  return <section className="mt-4 border-t pt-3" aria-label="Private checklist review"><h4>Review Checklist</h4><RecoveryStatus recovery={recovery} />
    <p role="status">{message}</p><button type="button" className="btn-secondary" disabled={busy} onClick={reload}>Reload This Private Proposal</button>
    {raw.pendingConfirmation && <button type="button" className="btn-secondary" disabled={busy || !recovery.ready} onClick={check}>Check Original Private Review Receipt</button>}
    {view && <>
      <h5>Original Selected Instructions</h5>{view.original.sources.map(source => <Source key={source.id} source={source} />)}
      {view.original.photo && (points
        ? <div><h5>Photo extraction — not horse identification</h5><p>{view.original.photo.label}, {when(view.original.photo.as_of)}. {view.original.photo.note}</p></div>
        : <div><h5>Photo observations — uncertain, not horse identification</h5><pre className="whitespace-pre-wrap">{JSON.stringify(view.original.photo.observations, null, 2)}</pre></div>)}
      {view.original.supplied_details && <p>Reviewer-supplied details, unverified: {view.original.supplied_details}</p>}
      <h5>AI-curated preparation proposal — not applied care</h5>
      {points ? <Pointed proposal={view.proposal} /> : <>
        {(view.proposal?.items || []).map((item, i) => <div key={i} className="border rounded p-2"><p>Preparation item {i + 1}: review these instructions before preparation; administration and completion are separate.</p>{item.sources.map(source => <Source key={source.id} source={source} />)}{item.questions?.map((q, n) => <p key={n}>Unverified AI question: {q}</p>)}</div>)}
        {['conflicts', 'ambiguities', 'missing_information'].map(key => <div key={key}>{(view.proposal?.[key] || []).map((text, i) => <p key={i}>Unverified AI concern: {text}</p>)}</div>)}
      </>}
      {view.not_sources?.length > 0 && <div><h5 id={notSourcesId}>This checklist doesn't read these</h5><ul aria-labelledby={notSourcesId}>{view.not_sources.map(row => <li key={row.id}>{row.label}. {row.note}</li>)}</ul></div>}
      {!view.source_current && <p role="alert">The original sources changed. This proposal cannot be confirmed; retain it as history and prepare from current sources.</p>}
      {points && !view.proposal?.answer_checked && <p role="alert">The AI answer could not be checked, so none of it is shown. The clarifications below are the app's own.</p>}
      {points && view.proposal?.answer_checked && !view.proposal?.source_references_valid && <p role="alert">An AI checklist item could not be checked, so this proposal cannot be confirmed.</p>}
      {!points && !view.proposal?.source_references_valid && <p role="alert">The proposal cites unavailable sources and cannot be confirmed.</p>}
      {view.reviewed_clarifications && <div><h5>Recorded private review clarifications</h5>{Object.entries(view.reviewed_clarifications).map(([key, text]) => <p key={key}>{text}</p>)}<p>Historical review only; current instructions still govern care.</p></div>}
      {(view.required_clarifications || []).map(item => <label className="block" key={item.id}>{item.message}<textarea aria-label={item.id} maxLength={2000} disabled={busy || Boolean(raw.pendingConfirmation)} value={raw.clarifications[item.id] || ""} onChange={e => { setConfirmed(false); setRaw({ ...raw, clarifications: { ...raw.clarifications, [item.id]: e.target.value } }); }} /></label>)}
      <label><input type="checkbox" checked={confirmed} disabled={!eligible} onChange={e => setConfirmed(e.target.checked)} /> I verified the source questions with the authorized care owner. Record a private reviewed checklist only.</label>
      <button type="button" className="btn-primary" disabled={!eligible || !confirmed} onClick={submit}>Confirm Private Review — No Care Changes</button>
    </>}
  </section>;
}
