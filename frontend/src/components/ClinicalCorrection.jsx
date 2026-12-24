import React, { useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { StatusPill } from "./Primitives";

// FF-06-R008-A: a vet record or an injury the barn corrected or marked (core/clinical_corrections.py). Every screen
// shows the current entry with its label and its history. A row the server sends as removed (recorded on the wrong
// horse) reads as one line and nothing else. Correct and Mark appear only where the server says this person may.

export const CORRECTION_LABELS = {
  corrected: "Corrected",
  entered_in_error: "Entered in error",
  duplicate: "Duplicate",
  wrong_horse: "Recorded on the wrong horse",
};
export const REMOVED_LINE = "An entry was removed: recorded on the wrong horse.";
export const MARKS = ["entered_in_error", "duplicate", "wrong_horse"];
export const VET_FIELDS = [
  ["title", "Title"], ["date", "Date", "date"], ["type", "Type"], ["vet_name", "Vet"], ["notes", "Notes", "textarea"],
  ["cost", "Cost", "number"], ["document_url", "Document link"],
];
export const INJURY_FIELDS = [
  ["title", "Title"], ["description", "Description", "textarea"], ["status", "Status"], ["severity", "Severity"],
  ["start_date", "Start date", "date"], ["rehab_plan", "Rehab plan", "textarea"],
];
// 3b (core/clinical_corrections.py, can_apply): on a visit for several horses, someone who may correct it for only some
// of them may change only what every horse's record reads alike. "all" is everything and a marking; null is nothing.
// The server sends it on every unmarked row; can_correct is for older copies, judged on the horse the visit is stored
// under, so it is read only from an older server, which sends no can_apply.
export const SHARED_FACTS = ["type", "date", "vet_name"];
export const rowLevel = (row) => {
  if (!row) return null;
  if (Object.prototype.hasOwnProperty.call(row, "can_apply")) return row.can_apply || null;
  return row.can_correct ? "all" : null;
};
export const fieldsAt = (level, fields) => (level === "shared" ? fields.filter(([k]) => SHARED_FACTS.includes(k)) : fields);
export const FINDING_LINE = "The vet's finding can only be changed by the vet. Ask their practice for an amended report, then record it as a new entry and mark this one.";
export const REPLACEMENT_GONE = "The entry chosen to replace it can't be used any more. Choose again, or mark it without one.";

// A row on the wrong horse that reaches a reader outside the barn's staff carries nothing but its id and the label.
export const isRemoved = (row) => row?.correction_state === "wrong_horse" && !("title" in row);

export function CorrectionLabel({ row }) {
  if (!row?.correction_state) return null;
  return (
    <span data-testid={`correction-label-${row.id}`} className="ml-2 inline-block align-middle">
      <StatusPill tone={row.correction_state === "corrected" ? "neutral" : "warning"}>
        {CORRECTION_LABELS[row.correction_state] || "Changed"}
      </StatusPill>
    </span>
  );
}

const shown = (value) => (value === null || value === undefined || value === "" ? "nothing" : String(value));

function entryLine(entry, fieldLabels) {
  const at = fmtDate(entry.at || entry.corrected_at);
  const by = entry.by_name || entry.corrected_by_name;
  const role = entry.by_role || entry.corrected_by_role;
  const changes = entry.kind === "corrected"
    ? Object.keys(entry.after || {}).map((k) => `${fieldLabels[k] || k.replace(/_/g, " ")}: ${shown((entry.before || {})[k])} → ${shown(entry.after[k])}`)
    : [];
  return { at, what: CORRECTION_LABELS[entry.kind] || "Changed", changes, reason: entry.reason, by: by ? `${by}${role ? ` (${role.replace(/_/g, " ")})` : ""}` : null };
}

export function CorrectionHistory({ row, fields = [] }) {
  const [open, setOpen] = useState(false);
  const entries = row?.corrections || [];
  if (!entries.length) return null;
  const labels = Object.fromEntries(fields.map(([k, label]) => [k, label]));
  return (
    <div className="mt-1.5 text-sm">
      <button type="button" className="text-equine-navy underline min-h-11 px-1" aria-expanded={open}
        onClick={() => setOpen((o) => !o)} data-testid={`correction-history-toggle-${row.id}`}>
        {open ? "Hide history" : `History (${entries.length})`}
      </button>
      {open && (
        <ul className="space-y-1.5 text-equine-inkMuted" data-testid={`correction-history-${row.id}`}>
          {entries.map((entry, index) => {
            const line = entryLine(entry, labels);
            return (
              <li key={entry.id || index} data-testid={`correction-entry-${row.id}-${index}`}>
                <div>{line.at} · {line.what}{line.by ? ` · by ${line.by}` : ""}</div>
                {line.changes.map((change) => <div key={change}>{change}</div>)}
                {line.reason && <div>Reason: {line.reason}</div>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

const detail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return typeof d === "string" ? d : fallback;
};

// A date field holding a stored time as well would show blank in a date picker: it stays a text field then.
const inputType = (type, value) => (type === "date" && value && !/^\d{4}-\d{2}-\d{2}$/.test(String(value)) ? "text" : type || "text");

// A form works from the row as it was when it opened: a list refresh meanwhile never becomes part of what it sends, and
// its version is the one the person saw, so the server refuses a save made over a newer one.
// FF-06-R008-B: opened from the owner side's request (``request``), it starts from what they asked, cites their file, and
// answers the request as it saves.
const asked = (request, k, fallback) => (request?.changes && k in request.changes ? request.changes[k] ?? "" : fallback);
// The file's route as the api client reads it (its base is already /api), and as an app path R008-A keeps as evidence.
export const requestFileRoute = (request, file) =>
  `/clinical-correction-requests/${encodeURIComponent(request.id)}/evidence/${encodeURIComponent(file.id)}`;
export const requestFilePath = (request, file) => `/api${requestFileRoute(request, file)}`;

export function CorrectForm({ row: current, kind, fields, onDone, onCancel, request, horseId }) {
  const [row] = useState(() => current);
  const [values, setValues] = useState(() => Object.fromEntries(fields.map(([k]) => [k, asked(request, k, row[k] ?? "")])));
  const [reason, setReason] = useState("");
  const [onFile, setOnFile] = useState(false);
  // FF-31-R002 PR C: a withheld file is never cited as evidence.
  const cited = (request?.attachments || []).find((file) => !file.withheld);
  const [evidence, setEvidence] = useState(() => (cited ? requestFilePath(request, cited) : ""));
  const [busy, setBusy] = useState(false);
  const vet = kind === "vet-records";
  const submit = async (e) => {
    e.preventDefault();
    const changes = {};
    fields.forEach(([k, , type]) => {
      const raw = values[k];
      const next = type === "number" ? (raw === "" ? null : Number(raw)) : (raw === "" ? null : raw);
      const before = row[k] === "" ? null : (row[k] ?? null);   // a blank and nothing are the same, as the server reads them
      if (before !== next) changes[k] = next;
    });
    setBusy(true);
    try {
      await api.post(`/${kind}/${encodeURIComponent(row.id)}/correction`, {
        version: row.correction_version || 0, changes, reason,
        ...(vet ? { evidence_on_file: onFile, evidence_url: evidence || null } : {}),
        ...(request ? { request_id: request.id } : horseId ? { horse_id: horseId } : {}),
      });
      toast.success(request ? "Corrected. The owner is told, and the earlier version is kept in its history."
        : "Corrected. The earlier version is kept in its history.");
      onDone?.();
    } catch (err) {
      toast.error(detail(err, "The correction wasn't saved."));
      if (err?.response?.status === 409) onDone?.();   // changed since it opened: close and reload, so it reopens on the new version
    }
    finally { setBusy(false); }
  };
  return (
    <form onSubmit={submit} className="mt-2 space-y-2" data-testid={`correction-form-${row.id}`}>
      {fields.map(([k, label, type]) => (
        <label key={k} className="block text-sm text-equine-inkMuted">{label}
          {type === "textarea"
            ? <textarea className="input-field mt-1 w-full" value={values[k]} onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))} data-testid={`correction-field-${k}`} />
            : <input className="input-field mt-1 w-full" type={inputType(type, values[k])} value={values[k]} onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))} data-testid={`correction-field-${k}`} />}
        </label>
      ))}
      <label className="block text-sm text-equine-inkMuted">Why is it being corrected?
        <textarea className="input-field mt-1 w-full" required value={reason} onChange={(e) => setReason(e.target.value)} data-testid="correction-reason" />
      </label>
      {vet && (
        <div className="text-sm text-equine-inkMuted space-y-1">
          <div>Check it against the original document.</div>
          {row.document_url && (
            <label className="flex items-center gap-2 min-h-11">
              <input type="checkbox" checked={onFile} onChange={(e) => setOnFile(e.target.checked)} data-testid="correction-on-file" />
              Checked against the document on file
            </label>
          )}
          <label className="block">Or link the document you checked it against
            <input className="input-field mt-1 w-full" value={evidence} onChange={(e) => setEvidence(e.target.value)} data-testid="correction-evidence" />
          </label>
        </div>
      )}
      <div className="flex gap-2">
        <button type="submit" className="btn-primary min-h-11" disabled={busy} data-testid="correction-save">Save correction</button>
        <button type="button" className="btn-secondary min-h-11" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

export function MarkForm({ row: current, kind, replacements, onDone, onCancel, request, horseId }) {
  const [row] = useState(() => current);
  const [state, setState] = useState(() => (MARKS.includes(request?.state) ? request.state : "entered_in_error"));
  const [reason, setReason] = useState("");
  const [replacedBy, setReplacedBy] = useState("");
  const [busy, setBusy] = useState(false);
  // As the server accepts them: an entry this person could correct, on the same horse, or on the wrong horse another.
  const choices = (replacements || []).filter((r) => r.id !== row.id && r.can_correct === true
    && (state === "wrong_horse" ? r.horse_id !== row.horse_id : r.horse_id === row.horse_id));
  const submit = async (e) => {
    e.preventDefault();
    if (replacedBy && !choices.some((r) => r.id === replacedBy)) {   // the list changed since it was chosen
      setReplacedBy("");
      toast.error(REPLACEMENT_GONE);
      return;
    }
    setBusy(true);
    try {
      await api.post(`/${kind}/${encodeURIComponent(row.id)}/marking`, {
        version: row.correction_version || 0, state, reason, replaced_by: replacedBy || null,
        ...(request ? { request_id: request.id } : horseId ? { horse_id: horseId } : {}),
      });
      toast.success(`Marked as ${CORRECTION_LABELS[state].toLowerCase()}. It stays in the record, labelled.`);
      onDone?.();
    } catch (err) {
      toast.error(detail(err, "The marking wasn't saved."));
      if (err?.response?.status === 409) onDone?.();
    }
    finally { setBusy(false); }
  };
  return (
    <form onSubmit={submit} className="mt-2 space-y-2" data-testid={`marking-form-${row.id}`}>
      <label className="block text-sm text-equine-inkMuted">Mark it as
        <select className="input-field mt-1 w-full" value={state} onChange={(e) => { setState(e.target.value); setReplacedBy(""); }} data-testid="marking-state">
          {MARKS.map((m) => <option key={m} value={m}>{CORRECTION_LABELS[m]}</option>)}
        </select>
      </label>
      <label className="block text-sm text-equine-inkMuted">Why?
        <textarea className="input-field mt-1 w-full" required value={reason} onChange={(e) => setReason(e.target.value)} data-testid="marking-reason" />
      </label>
      {choices.length > 0 && (
        <label className="block text-sm text-equine-inkMuted">The entry that replaces it (optional)
          <select className="input-field mt-1 w-full" value={replacedBy} onChange={(e) => setReplacedBy(e.target.value)} data-testid="marking-replacement">
            <option value="">None</option>
            {choices.map((r) => <option key={r.id} value={r.id}>{[r.horse_name, r.title, fmtDate(r.date || r.created_at)].filter(Boolean).join(" · ")}</option>)}
          </select>
        </label>
      )}
      <div className="flex gap-2">
        <button type="submit" className="btn-primary min-h-11" disabled={busy} data-testid="marking-save">Mark it</button>
        <button type="button" className="btn-secondary min-h-11" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

// ``horseId``: the horse whose page this is, so the server judges from it (3b); the barn-wide list names none.
export function CorrectionActions({ row, kind, fields, replacements, onSaved, horseId }) {
  const [mode, setMode] = useState(null);   // null, "ask", "finding", "correct" or "mark"
  const level = rowLevel(row);
  if (!level) return null;
  const done = () => { setMode(null); onSaved?.(); };
  const vet = kind === "vet-records";
  return (
    <div className="mt-1.5 text-sm" data-testid={`correction-actions-${row.id}`}>
      {mode === null && (
        <div className="flex gap-2">
          <button type="button" className="btn-secondary min-h-11" onClick={() => setMode(vet ? "ask" : "correct")} data-testid={`correct-${row.id}`}
            aria-label={`Correct ${row.title || "this entry"}`}>Correct</button>
          {level === "all" && (
            <button type="button" className="btn-secondary min-h-11" onClick={() => setMode("mark")} data-testid={`mark-${row.id}`}
              aria-label={`Mark ${row.title || "this entry"}`}>Mark</button>
          )}
        </div>
      )}
      {mode === "ask" && (
        <div className="space-y-2" data-testid={`correction-ask-${row.id}`}>
          <div className="text-equine-inkMuted">What's wrong with it?</div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary min-h-11" onClick={() => setMode("correct")} data-testid="correction-typed-wrong">It was typed wrong</button>
            <button type="button" className="btn-secondary min-h-11" onClick={() => setMode("finding")} data-testid="correction-finding">The vet's finding is wrong</button>
            <button type="button" className="btn-secondary min-h-11" onClick={() => setMode(null)}>Cancel</button>
          </div>
        </div>
      )}
      {mode === "finding" && (
        <div className="space-y-2">
          <div className="text-equine-inkMuted" data-testid="correction-finding-line">{FINDING_LINE}</div>
          <button type="button" className="btn-secondary min-h-11" onClick={() => setMode(null)}>OK</button>
        </div>
      )}
      {mode === "correct" && <CorrectForm row={row} kind={kind} fields={fieldsAt(level, fields)} horseId={horseId} onDone={done}
        onCancel={() => setMode(null)} />}
      {mode === "mark" && <MarkForm row={row} kind={kind} replacements={replacements} horseId={horseId} onDone={done}
        onCancel={() => setMode(null)} />}
    </div>
  );
}
