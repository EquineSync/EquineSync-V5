import useCareRead from "../hooks/useCareRead";
// G1 A13 (V5F-028, -029, -030; founder decision 20 Sep 2026): no horse's
// story may be lost across a change of owner or care provider. Passport and
// registry identity, reasoned corrections that keep the prior value in the
// horse's history, and duplicate reconciliation with a reason, all over the
// APIs that existed since Gate 6 and were never surfaced.
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { BookOpen, GitMerge, History } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { isNativeShell } from "../lib/nativeShell";
import { Card, StatusPill } from "./Primitives";
import HorsePassportView from "./HorsePassportView";

const FIELD_LABELS = {
  name: "Name", breed: "Breed", color: "Color", age: "Age", height_hands: "Height (hands)", microchip_number: "Microchip number",
  tattoo_number: "Tattoo number", registry_numbers: "Registry numbers", date_of_birth: "Date of birth", sex: "Sex",
};
const label = (key) => FIELD_LABELS[key] || String(key).replace(/_/g, " ");
const show = (value) => (value == null || value === "" ? "—" : Array.isArray(value) ? value.join(", ") || "—" : String(value));
const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";

export default function HorseIdentityPanel({ horseId, onChanged, refresh = 0 }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [horses, setHorses] = useState([]);
  const [passportRead, setPassportRead] = useState(0);

  const read=useCareRead(()=>{setData(null);setHorses([]);},horseId);
  const load = useCallback(() => read(`/horses/${horseId}/identity`).then((r) => { setData(r.data); setError(null); })
    .catch((err) => setError(err?.response?.status === 403 ? "Identity records are managed by an admin or barn manager." : (err?.response?.data?.detail || "Could not load identity records."))), [horseId,read]);
  useEffect(() => { load(); read("/horses").then((r) => setHorses(Array.isArray(r.data) ? r.data : [])).catch(() => setHorses([])); }, [load,read]);
  useEffect(() => { if (refresh) load(); }, [refresh, load]);   // a save beside this panel: the fields re-read, its open forms stay

  if (error) return <Card hover={false}><div className="text-sm text-equine-inkMuted" data-testid="horse-identity-error">{error}</div></Card>;
  if (!data) return <Card hover={false}><div className="text-sm text-equine-inkMuted">Loading identity…</div></Card>;

  // The passport card reads on its own; a save here re-reads it too.
  const changed = () => { load(); onChanged?.(); setPassportRead((n) => n + 1); };
  const merged = data.horse?.lifecycle_state === "merged";

  return (
    <div className="space-y-6" data-testid="horse-identity-panel">
      {merged && (
        <Card hover={false} data-testid="horse-identity-merged-banner">
          <div className="text-equine-ivory">This profile was reconciled into another horse{data.merged_into?.target_horse_name ? `: ${data.merged_into.target_horse_name}` : ""}.</div>
          <div className="text-sm text-equine-inkMuted mt-1">Reason: {data.merged_into?.reason || "—"} · {fmtDate(data.merged_into?.created_at)}{data.merged_into?.created_by_name ? ` · by ${data.merged_into.created_by_name}` : ""}</div>
          {data.merged_into?.target_horse_id && <Link to={`/horses/${data.merged_into.target_horse_id}`} className="text-equine-deepIce text-sm mt-2 inline-block">Open the surviving profile</Link>}
        </Card>
      )}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <IdentityCard horse={data.horse} fields={data.identity_fields} />
        <PassportCard key={`${horseId}-PassportCard`} horseId={horseId} passport={data.passport} onSaved={changed} disabled={merged} />
      </div>
      <HorsePassportView key={`${horseId}-passport-${passportRead}`} horseId={horseId} purpose="owner_view" />
      {data.identity_notes?.length > 0 && <Card data-testid="horse-identity-notes">
        <div className="label-eyebrow mb-1">Passport Notes</div>
        <ul className="space-y-2 text-[15px] text-equine-ivory">
          {data.identity_notes.map((row) => <li key={row.id}>{fmtDate(row.created_at)}: {row.note}</li>)}
        </ul>
      </Card>}
      <CorrectionsCard key={`${horseId}-CorrectionsCard`} horseId={horseId} horse={data.horse} fields={data.identity_fields} corrections={data.corrections} onSaved={changed} disabled={merged || data.corrections_open === false} />
      {data.merge_run && <MergeRunStatus key={data.merge_run.id} horseId={horseId} run={data.merge_run} onDone={load} />}
      <ReconcileCard key={`${horseId}-ReconcileCard`} read={read} horseId={horseId} horse={data.horse} candidates={data.duplicate_candidates} mergedFrom={data.merged_from} horses={horses} onSaved={changed} disabled={merged} />
    </div>
  );
}

const IdentityCard = ({ horse, fields }) => (
  <Card data-testid="horse-identity-fields">
    <div className="label-eyebrow mb-1">Identity</div>
    <h3 className="font-display text-2xl text-equine-ivory mb-3">Registry and Marks</h3>
    <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-[15px]">
      {fields.filter((f) => !["name", "breed", "color", "age", "height_hands"].includes(f)).map((f) => (
        <React.Fragment key={f}><dt className="text-equine-inkMuted">{label(f)}</dt><dd className="text-equine-ivory" data-testid={`horse-identity-${f}`}>{show(horse[f])}</dd></React.Fragment>
      ))}
    </dl>
    <div className="text-sm text-equine-inkMuted mt-3">Change any of these through a correction below, so the prior value stays in the horse's history.</div>
  </Card>
);

const PASSPORT_NOT_ASKED = "Passport recorded. Its microchip number wasn't sent to the owner. To ask them, enter it as the Microchip number in the form above and choose Send to the owner.";
const PASSPORT_UNCONFIRMED = "Passport recorded. Its microchip number was sent to the owner a moment ago, and it isn't confirmed yet that they were told. In a minute, reload the page and check the request, and try again there if it says they weren't.";
const PASSPORT_REQUEST_OPEN = "Passport recorded. Its microchip number wasn't sent to the owner, because your earlier request to change the microchip number is still waiting for a decision. To send this one, withdraw that request, then enter the number as the Microchip number in the form above and choose Send to the owner.";

function PassportCard({ horseId, passport, onSaved, disabled }) {
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({});
  const [busy, setBusy] = useState(false);
  // FF-06-R007: the passport stands either way. A microchip number it couldn't ask of the owner is said, with how to send
  // it, and so is one sent a moment ago whose notice to the owner isn't confirmed yet. Said here, where a direct answer
  // and a receipt recovered after a reload both complete, so it is said once either way.
  const passportSaved = (ack) => {
    const notAsked = ack?.identity_request;
    if (notAsked?.state === "not_asked") toast.warning(notAsked.reason === "request_open" ? PASSPORT_REQUEST_OPEN : PASSPORT_NOT_ASKED);
    else if (notAsked?.state === "unconfirmed") toast.warning(PASSPORT_UNCONFIRMED);
    else toast.success("Passport recorded");
    setEditing(false); onSaved();
  };
  const editor = useCareEditor({ name: "passport", subjectId: horseId, form, setForm, enabled: !disabled,
    label: "Horse passport", onSuccess: passportSaved, onRestore: () => setEditing(true), onLock: () => setEditing(false) });
  const begin = () => { setForm({ passport_number: passport?.passport_number || "", registry_name: passport?.registry_name || "", microchip_number: passport?.microchip_number || "", issued_by: passport?.issued_by || "", document_url: passport?.document_url || "", notes: passport?.notes || "" }); setEditing(true); };
  const save = async (e) => {
    e.preventDefault(); if (editor.disabled) return; setBusy(true);
    try { await editor.execute("save", form); }   // completes through onSuccess (passportSaved, above)
    catch (err) { toast.error(err?.response?.data?.detail || "Could not record the passport"); }
    finally { setBusy(false); }
  };
  return (
    <Card data-testid="horse-passport-card">
      <div className="flex items-start justify-between gap-3">
        <div><div className="label-eyebrow mb-1">Passport</div><h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><BookOpen className="w-5 h-5 text-equine-lilac" /> Passport</h3></div>
        {!editing && !disabled && <button type="button" onClick={begin} data-testid="horse-passport-edit" className="btn-secondary text-sm !py-2 !px-3">{passport ? "Update" : "Record passport"}</button>}
      </div>
      <CareEditorStatus editor={editor} />
      {!editing ? (
        passport ? (
          <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-[15px] mt-3">
            {[["passport_number", "Passport number"], ["registry_name", "Registry"], ["microchip_number", "Microchip"], ["issued_by", "Issued by"]].map(([k, l]) => (
              <React.Fragment key={k}><dt className="text-equine-inkMuted">{l}</dt><dd className="text-equine-ivory" data-testid={`horse-passport-${k}`}>{show(passport[k])}</dd></React.Fragment>
            ))}
            {passport.document_url && <><dt className="text-equine-inkMuted">Document</dt><dd><a href={passport.document_url} target="_blank" rel="noreferrer" className="text-equine-deepIce underline underline-offset-2">Open</a></dd></>}
            {passport.notes && <><dt className="text-equine-inkMuted">Notes</dt><dd className="text-equine-ivory">{passport.notes}</dd></>}
            <dt className="text-equine-inkMuted">Recorded</dt><dd className="text-equine-ivory">{fmtDate(passport.updated_at)}</dd>
          </dl>
        ) : <div className="text-sm text-equine-inkMuted mt-3" data-testid="horse-passport-empty">No passport recorded yet.</div>
      ) : (
        <form onSubmit={save} className="mt-3 space-y-3" data-testid="horse-passport-form">
          {[["passport_number", "Passport number"], ["registry_name", "Registry"], ["microchip_number", "Microchip number"], ["issued_by", "Issued by"], ["document_url", "Document link"]].map(([k, l]) => (
            <label key={k} className="block"><div className="label-eyebrow mb-1.5">{l}</div><input disabled={editor.busy || editor.pending || editor.locked} value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} data-testid={`horse-passport-input-${k}`} className={input} /></label>
          ))}
          <label className="block"><div className="label-eyebrow mb-1.5">Notes</div><textarea disabled={editor.busy || editor.pending || editor.locked} rows={2} value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} className={input} /></label>
          <div className="flex gap-2 justify-end"><button type="button" onClick={() => editor.guardLeave(() => setEditing(false))} className="btn-secondary">Cancel</button><button type="submit" disabled={busy || editor.disabled} data-testid="horse-passport-save" className="btn-primary disabled:opacity-50">{busy ? "Saving…" : "Save passport"}</button></div>
        </form>
      )}
    </Card>
  );
}

function CorrectionsCard({ horseId, horse, fields, corrections, onSaved, disabled }) {
  const [field, setField] = useState("microchip_number");
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [evidence, setEvidence] = useState("");
  const [busy, setBusy] = useState(false);
  const editor = useCareEditor({ name: "correction", subjectId: horseId,
    form: { field, value, reason, evidence }, setForm: saved => { setField(saved.field || "microchip_number"); setValue(saved.value || ""); setReason(saved.reason || ""); setEvidence(saved.evidence || ""); },
    enabled: !disabled, onSuccess: () => { setValue(""); setReason(""); setEvidence(""); return onSaved(); }, label: "Horse identity correction" });
  const canSubmit = reason.trim().length > 0 && !busy && !editor.disabled;
  const submit = async (e) => {
    e.preventDefault(); if (!canSubmit) return; setBusy(true);
    const parsed = field === "registry_numbers" ? value.split(",").map((s) => s.trim()).filter(Boolean) : ["age", "height_hands"].includes(field) && value.trim() !== "" && !Number.isNaN(Number(value)) ? Number(value) : value.trim();
    try {
      const result = await editor.execute("save", { reason: reason.trim(), updates: { [field]: parsed }, evidence_url: evidence.trim() || null });
      if (!result) return;
      toast.success("Correction recorded; the prior value stays in the history");
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not record the correction"); }
    finally { setBusy(false); }
  };
  return (
    <Card data-testid="horse-corrections-card">
      <div className="label-eyebrow mb-1">Corrections</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><History className="w-5 h-5 text-equine-lilac" /> Reasoned corrections</h3>
      <p className="text-sm text-equine-inkMuted mt-1 mb-4">A correction changes the record and keeps what it replaced, with the reason and who made it.</p>
      <CareEditorStatus editor={editor} />
      {!disabled && (
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-5">
          <label className="block"><div className="label-eyebrow mb-1.5">Field</div>
            <select disabled={editor.busy || editor.pending || editor.locked} value={field} onChange={(e) => { setField(e.target.value); setValue(""); }} data-testid="horse-correction-field" className={input}>{fields.map((f) => <option key={f} value={f}>{label(f)}</option>)}</select>
            <div className="text-sm text-equine-inkMuted mt-1">Now: {show(horse[field])}</div>
          </label>
          <label className="block"><div className="label-eyebrow mb-1.5">Corrected value</div><input disabled={editor.busy || editor.pending || editor.locked} value={value} onChange={(e) => setValue(e.target.value)} data-testid="horse-correction-value" placeholder={field === "registry_numbers" ? "Comma-separated" : ""} className={input} /></label>
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Reason (required)</div><input disabled={editor.busy || editor.pending || editor.locked} value={reason} onChange={(e) => setReason(e.target.value)} data-testid="horse-correction-reason" className={input} /></label>
          <label className="block md:col-span-3"><div className="label-eyebrow mb-1.5">Evidence link (optional)</div><input disabled={editor.busy || editor.pending || editor.locked} value={evidence} onChange={(e) => setEvidence(e.target.value)} data-testid="horse-correction-evidence" className={input} /></label>
          <div className="flex items-end"><button type="submit" disabled={!canSubmit} data-testid="horse-correction-submit" className="btn-primary w-full disabled:opacity-40">{busy ? "Saving…" : "Record correction"}</button></div>
        </form>
      )}
      {corrections.length === 0 ? <div className="text-sm text-equine-inkMuted" data-testid="horse-corrections-empty">No corrections recorded.</div> : corrections.map((c) => (
        <div key={c.id} className="py-3 hairline" data-testid={`horse-correction-${c.id}`}>
          {Object.entries(c.updates || {}).map(([k, v]) => (
            <div key={k} className="text-equine-ivory text-[15px]"><span className="text-equine-inkMuted">{label(k)}:</span> <span className="line-through text-equine-inkMuted">{show(c.previous?.[k])}</span> → {show(v)}</div>
          ))}
          {Object.keys(c.updates || {}).length === 0 && <div className="text-equine-ivory text-[15px]">Note recorded, no field changed</div>}
          <div className="text-sm text-equine-inkMuted mt-0.5">{c.reason} · {fmtDate(c.created_at)}{c.created_by_name ? ` · by ${c.created_by_name}` : ""}{c.evidence_url ? <> · <a href={c.evidence_url} target="_blank" rel="noreferrer" className="text-equine-deepIce underline underline-offset-2">evidence</a></> : null}</div>
        </div>
      ))}
    </Card>
  );
}

// Founder C81: one pass at a time while this panel is open; a sweep on the server finishes it otherwise.
function MergeRunStatus({ horseId, run, onDone }) {
  const [current, setCurrent] = useState(run);
  const [stalled, setStalled] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    let timer;
    const step = async (row) => {
      if (!live) return;
      if (row.state !== "running") { onDone?.(); return; }
      try {
        const { data } = await api.post(`/horses/${horseId}/merge-runs/${row.id}/continue`);
        if (live) { setCurrent(data); timer = setTimeout(() => step(data), 800); }
      } catch { if (live) setStalled(true); }
    };
    if (run.state === "running") step(run);
    return () => { live = false; clearTimeout(timer); };
  }, [horseId, run, onDone, attempt]);
  const text = current.state === "running" ? `Moving records: ${current.moved} so far. You can leave this page; it carries on.`
    : current.state === "completed" ? `Records moved: ${current.moved}.`
      : `Records moved: ${current.moved}. ${current.left} stayed on the old profile for someone to sort out.`;
  return (
    <p className="text-sm mb-3" data-testid="merge-run-status">
      {text}
      {stalled && current.state === "running" && <button type="button" className="underline ml-2" data-testid="merge-run-continue" onClick={() => { setStalled(false); setAttempt((n) => n + 1); }}>Continue</button>}
    </p>
  );
}

// Founder C81: what a merge would do, before it does. Only while the server offers it (merge_moves_records).
function MergePreview({ horseId, sourceId, read, onRefused, readAgain, urgentRead, onUrgentRead }) {
  const [preview, setPreview] = useState(null);
  useEffect(() => {
    let live = true;
    setPreview(null);
    onRefused(Boolean(sourceId), undefined);   // no merge until the preview has answered
    if (sourceId) read(`/horses/${horseId}/merge-preview?source_horse_id=${encodeURIComponent(sourceId)}`)
      .then((r) => { if (live) { setPreview(r.data); onRefused((r.data?.refused || []).length > 0, r.data?.version, r.data?.other_urgent_change || null); } })
      .catch(() => { if (live) { setPreview(null); onRefused(false, undefined); } });
    return () => { live = false; };
  }, [horseId, sourceId, read, onRefused, readAgain]);
  if (!preview) return null;
  const moved = Object.entries(preview.moves || {}).map(([group, count]) => `${count} ${group}`).join(", ");
  return (
    // Its own grid cell, across the form, only when there is a preview: with none (the switch off, or no duplicate
    // chosen) nothing takes a row, so Merge stays beside the two fields as before #1469.
    <div className="md:col-span-3 text-sm space-y-1" data-testid="merge-preview">
      {(preview.refused || []).map((row) => <p key={row.code} role="alert" data-testid={`merge-refused-${row.code}`}>{row.message}</p>)}
      <p>{moved ? `Moves to this horse: ${moved}.` : "Nothing to move."}</p>
      {preview.owner_comes_across && <p data-testid="merge-owner-comes-across">This horse has no owner on file, so the other profile's owner comes across.</p>}
      {preview.kept_as_they_are?.length > 0 && <p>Both profiles have some of the same one-per-horse records. This horse's stay, and the other's stay on the old profile.</p>}
      {/* The server says when the other profile's care plan stays (own_care_plan_stays): never inferred here. */}
      {preview.care_plan_comes_across === true && <p data-testid="merge-care-plan-comes-across">{carePlanComesAcross(preview)}</p>}
      {preview.other_urgent_change && (
        <div className="space-y-1" data-testid="merge-urgent-change">
          <p role="alert">{urgentChangeSentence(preview.other_urgent_change)}</p>
          {/* Read it before ticking. On the web it opens in a new tab; in the native shell in-app (never a WebView's
              new tab, which can open a signed-out browser), and this form's draft comes back on return (useCareEditor). */}
          <p><OtherPlanLink sourceId={sourceId} /></p>
          <label className="flex items-start gap-2"><input type="checkbox" checked={urgentRead === true} onChange={(e) => onUrgentRead(e.target.checked)} data-testid="merge-urgent-change-read" className="mt-0.5" /><span>{preview.other_urgent_change.urgent === false ? "I've read the other profile's care plan, and this horse's plan covers it." : "I've read the urgent change, and this horse's plan covers it."}</span></label>
        </div>
      )}
      {preview.own_care_plan_stays === true && <p data-testid="merge-care-plan-stays">The other profile has its own care plan. It stays on the old profile with any change history, and this horse keeps its own. Compare the two before you merge. Afterwards the old plan stays readable from "Reconciled into this profile" on this page.</p>}
      {Object.keys(preview.stays || {}).length > 0 && <p data-testid="merge-stays">Signed, financial and finished records, and records of work done, stay on the old profile, linked from this horse.</p>}
      {Object.keys(preview.running_money || {}).length > 0 && <p data-testid="merge-running-money">Recurring charges stay as they are. End them and set them up again here.</p>}
      {(preview.same_work?.check || []).filter((item) => item.why === "hay_instruction_stays").map((item, index) => (
        <p key={`hay-${index}`} data-testid="merge-hay-instruction-stays">Both profiles have their own feed task for the {item.meal || "same"} meal, and one of them follows a hay instruction. The other profile's stays on the old profile with its planned feedings, so after the merge check this horse isn't fed twice.</p>
      ))}
      {preview.same_medications?.length > 0 && <p>Both profiles list {preview.same_medications.join(", ")}. Check for doubles after the merge.</p>}
      {preview.differences?.length > 0 && <p>The other profile says something different for: {preview.differences.map((f) => label(f).toLowerCase()).join(", ")}. This horse's details stand.</p>}
      <p className="text-equine-inkMuted">{preview.name_only_note}</p>
    </div>
  );
}

function OtherPlanLink({ sourceId }) {
  // #care-plan-changes is CarePlanChangesPanel's card, where the change is listed; it scrolls itself into view once loaded.
  const to = `/horses/${encodeURIComponent(sourceId)}?tab=care#care-plan-changes`;
  const label = "Open the other profile's care plan";
  if (isNativeShell()) return <Link to={to} data-testid="merge-urgent-change-open-plan" className="underline">{label}</Link>;
  return <><a href={to} target="_blank" rel="noopener noreferrer" data-testid="merge-urgent-change-open-plan" className="underline">{label}</a> (opens in a new tab)</>;
}

// The other profile's urgent care change, when its plan stays behind (the lead's wording, 13 Nov 2026). changed_at is
// the barn's local date from the server ("YYYY-MM-DD"), shown as that calendar day, never shifted by the viewer's zone.
export function urgentChangeSentence(change) {
  const [y, m, d] = String(change.changed_at || "").split("-").map(Number);
  const date = y && m && d ? new Date(y, m - 1, d).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "recently";
  const why = change.reason ? `, "${change.reason}"` : "";
  // urgent false is Care's fallback: someone there is held for an urgent change, none is found, and the change shown is
  // the current routine one. Never call that one urgent. A missing field (an older server) keeps the urgent wording.
  if (change.urgent === false) {
    const latest = y && m && d ? `The other profile's latest change, from ${date}, is ${change.what}${why}.` : `The other profile's latest change is ${change.what}${why}.`;
    return `Staff on the other profile still have an urgent care change to read. ${latest} The plan stays on the old profile, so people working on this horse's own tasks will not be asked about it. Read the other profile's plan and make sure this horse's plan covers it before you merge.`;
  }
  const later = change.followed_by_later_change === true ? " A later change followed it, but staff there haven't all read the urgent one yet." : "";
  return `The other profile has an urgent care change from ${date}: ${change.what}${why}.${later} It stays on the old profile with its plan, so people working on this horse's own tasks will not be asked about it. Make sure this horse's plan covers it before you merge.`;
}

// The other profile's care plan comes across to a horse with none (the lead, 12 Nov 2026). Each part is the server's own
// field: whether its history stays behind, and whether anyone will be asked to review it (only while reviews are on).
export function carePlanComesAcross(preview) {
  const history = preview.other_history_stays === true;
  const asked = preview.staff_asked_to_review === true;
  if (history) {
    return asked
      ? "This horse has no care plan yet, so the other profile's care plan comes across. Its change history stays on the old profile, and staff on this horse will be asked to review the plan."
      : "This horse has no care plan yet, so the other profile's care plan comes across. Its change history stays on the old profile.";
  }
  return asked
    ? "This horse has no care plan yet, so the other profile's care plan comes across, and staff on this horse will be asked to review it."
    : "This horse has no care plan yet, so the other profile's care plan comes across.";
}

function ReconcileCard({ horseId, horse, candidates, mergedFrom, horses, onSaved, disabled, read }) {
  const [sourceId, setSourceId] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const editor = useCareEditor({ name: "reconcile", subjectId: horseId, form: { sourceId, reason },
    setForm: saved => { setSourceId(saved.sourceId || ""); setReason(saved.reason || ""); }, enabled: !disabled, onSuccess: () => { setSourceId(""); setReason(""); return onSaved(); }, label: "Duplicate horse reconciliation" });
  const options = horses.filter((h) => h.id !== horseId && h.lifecycle_state !== "merged");
  const [refused, setRefused] = useState(false);
  const [previewVersion, setPreviewVersion] = useState(undefined);
  const [urgent, setUrgent] = useState(null);   // the other profile's urgent change: the merge waits for the tick
  const [urgentRead, setUrgentRead] = useState(false);
  const previewed = useCallback((no, version, urgentChange) => { setRefused(no); setPreviewVersion(version); setUrgent(urgentChange || null); setUrgentRead(false); }, []);
  const [readAgain, setReadAgain] = useState(0);   // a refused merge may mean the preview changed
  const canSubmit = sourceId && reason.trim().length > 0 && !busy && !editor.disabled && !refused && (!urgent || urgentRead);
  const submit = async (e) => {
    e.preventDefault(); if (!canSubmit) return; setBusy(true);
    try { if (!await editor.execute("merge", { source_horse_id: sourceId, reason: reason.trim(), ...(previewVersion ? { preview_version: previewVersion } : {}), ...(urgent && urgentRead ? { urgent_change_read: true } : {}) })) { setReadAgain((n) => n + 1); return; } toast.success("Duplicate reconciled into this profile"); }
    catch (err) { setReadAgain((n) => n + 1); toast.error(err?.response?.data?.detail?.message || err?.response?.data?.detail || "Could not reconcile"); }
    finally { setBusy(false); }
  };
  return (
    <Card data-testid="horse-reconcile-card">
      <div className="label-eyebrow mb-1">Duplicates</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><GitMerge className="w-5 h-5 text-equine-lilac" /> Reconcile a duplicate profile</h3>
      <p className="text-sm text-equine-inkMuted mt-1 mb-4">The other profile is marked merged into this one and kept, so nothing recorded under it is lost. A reason is required.</p>
      <CareEditorStatus editor={editor} />
      {candidates.length > 0 && (
        <div className="mb-4" data-testid="horse-duplicate-candidates">
          <div className="label-eyebrow mb-1.5">Likely Duplicates</div>
          {candidates.map((c) => (
            <button type="button" key={c.id} onClick={() => setSourceId(c.id)} data-testid={`horse-duplicate-candidate-${c.id}`} className={`w-full text-left py-2 hairline flex items-center justify-between gap-3 ${sourceId === c.id ? "text-equine-deepIce font-medium" : "text-equine-ivory"}`}>
              <span>{c.name} <span className="text-equine-inkMuted text-sm">{[c.breed, c.color].filter(Boolean).join(" · ")}</span></span>
              <StatusPill tone="warning">same {c.match}</StatusPill>
            </button>
          ))}
        </div>
      )}
      {!disabled && (
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <label className="block"><div className="label-eyebrow mb-1.5">Duplicate profile</div>
            <select disabled={editor.busy || editor.pending || editor.locked} value={sourceId} onChange={(e) => setSourceId(e.target.value)} data-testid="horse-reconcile-source" className={input}><option value="">Choose a horse…</option>{options.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}</select>
          </label>
          <label className="block"><div className="label-eyebrow mb-1.5">Reason (required)</div><input disabled={editor.busy || editor.pending || editor.locked} value={reason} onChange={(e) => setReason(e.target.value)} data-testid="horse-reconcile-reason" className={input} /></label>
          {/* The preview (and its tick) comes before the button, so a keyboard user ticks and then reaches Merge. It is
              a grid child only when shown, so without one the button keeps its place beside the two fields. */}
          <MergePreview horseId={horseId} sourceId={sourceId} read={read} onRefused={previewed} readAgain={readAgain} urgentRead={urgentRead} onUrgentRead={setUrgentRead} />
          <div className="flex items-end md:col-start-3"><button type="submit" disabled={!canSubmit} data-testid="horse-reconcile-submit" className="btn-primary w-full disabled:opacity-40">{busy ? "Reconciling…" : `Merge into ${horse.name || "this profile"}`}</button></div>
        </form>
      )}
      {mergedFrom.length > 0 && (
        <div className="mt-4" data-testid="horse-merged-from">
          <div className="label-eyebrow mb-1.5">Merged Profiles</div>
          {mergedFrom.map((m) => (
            <div key={m.id} className="py-2 hairline text-sm" data-testid={`horse-merged-from-${m.id}`}>
              <Link to={`/horses/${m.source_horse_id}`} className="text-equine-ivory hover:text-equine-deepIce">{m.source_horse_name || m.source_horse_id}</Link>
              <span className="text-equine-inkMuted"> · {m.reason} · {fmtDate(m.created_at)}{m.created_by_name ? ` · by ${m.created_by_name}` : ""}</span>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
