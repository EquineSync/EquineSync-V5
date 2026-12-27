import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, track } from "../../lib/api";
import { toast } from "sonner";
import { Card } from "../Primitives";
import { Plus, Upload, Download, AlertTriangle } from "lucide-react";
import { Field, Select } from "./FormPrimitives";
import useOperationalRecovery, { useOperationalContext } from "../../hooks/useOperationalRecovery";
import usePrivateAttachments from "../../hooks/usePrivateAttachments";
import OperationalRecoveryStatus from "./OperationalRecoveryStatus";
import { requestRecoveryLeave } from "../../lib/recoveryLifecycle";
import { newHorseFields, useNewHorseTurnout } from "../../lib/turnoutLocation";

// A record type's name in a button or heading: small words stay lowercase unless they come first (no name ends in
// one), and both halves of a hyphenated word take a capital. Sentences keep the name lowercase.
const SMALL_WORDS = new Set("a an the and but or nor for so yet as at by in of on per to via".split(" "));
const inTitle = (words) => words.replace(/[a-z][a-z']*/gi, (word, at) => (
  words[at - 1] === " " && SMALL_WORDS.has(word) ? word : word[0].toUpperCase() + word.slice(1)));

/**
 * CsvImportPanel — paste-or-upload, preview, then commit. Shared by every
 * onboarding step that accepts a CSV and by the Bulk Import page.
 *
 * The API classifies every row. Only explicitly selected ready rows may be
 * imported; duplicate, held, invalid and unselected rows retain their outcomes.
 * Recovery restores input, never the selection or its review approval.
 */
export const CsvImportPanel = ({ kind, label, onImported, onAnyChange = () => {}, defaultOpen = false }) => {
  const [csvOpen, setCsvOpen] = useState(defaultOpen);
  const [csvText, setCsvText] = useState("");
  const [preview, setPreview] = useState(null);
  const [selectedIndexes, setSelectedIndexes] = useState([]);
  const [previewing, setPreviewing] = useState(false);
  const fileRef = useRef();
  const [rowResults, setRowResults] = useState(null);
  const resultGeneration = useRef(0);
  const attachments = usePrivateAttachments({ adapter: "onboarding_csv", subjectId: kind, sourceVersion: "operational-onboarding:v1" });
  const previewGate = useRef(false);
  const inputVersion = useRef(0);
  const noun = label || kind.replace(/_/g, " ");
  const editor = useOperationalRecovery({ adapter: "onboarding_csv", subjectId: kind, action: `csv-${kind}`,
    form: csvText, setForm: setCsvText, emptyForm: "", csv: true, label: `${noun} CSV import`,
    retainOnSuccess: () => true,
    onRestore: () => { inputVersion.current += 1; setCsvOpen(true); setPreview(null); setSelectedIndexes([]); },
    onLock: () => { inputVersion.current += 1; setPreview(null); setSelectedIndexes([]); resultGeneration.current += 1; setRowResults(null); setPreviewing(false); if (fileRef.current) fileRef.current.value = ""; },
    onDiscard: () => { inputVersion.current += 1; setPreview(null); setSelectedIndexes([]); if (fileRef.current) fileRef.current.value = ""; },
    onSuccess: async (result) => {
      if (result.cancelled_at) {
        // FF-05-R012: this exact file and selection were imported before and the rest was cancelled.
        editor.setError(`This file was imported before (${result.created} ${noun} saved) and the rest was cancelled. Saved rows keep their results; edit the file to import the rows you still need.`);
        setCsvOpen(true); setPreview(null); setSelectedIndexes([]); if (fileRef.current) fileRef.current.value = "";
        return;
      }
      const parts = [`Imported ${result.created} ${noun}`];
      if (result.skipped) parts.push(`${result.skipped} skipped (duplicates)`);
      if (result.held) parts.push(`${result.held} held for guardian review`);
      if (result.errors) parts.push(`${result.errors} errors`);
      const unfinished = result.held > 0 || result.errors > 0 || result.pending > 0 || result.not_started > 0;
      if (result.pending) parts.push(`${result.pending} awaiting confirmation`);
      if (result.not_started) parts.push(`${result.not_started} not started`);
      if (unfinished) editor.setError(`${parts.join(" · ")}. Your original text and row results are retained. Only invalid or untouched rows may be retried; uncertain rows need receipt reconciliation.`);
      else toast.success(parts.join(" · "));
      track("onboarding.csv_imported", { kind, created: result.created, skipped: result.skipped, held: result.held });
      setCsvOpen(true); setPreview(null); setSelectedIndexes([]); if (fileRef.current) fileRef.current.value = "";
      await onImported?.(result);
    },
  });
  // Leave room for JSON, encryption and envelope overhead. Oversize input is
  // visible but cannot be submitted under a false recovery guarantee.
  const oversized = new Blob([JSON.stringify(csvText)]).size > 180 * 1024;
  const changeText = (text) => { inputVersion.current += 1; setCsvText(text); setPreview(null); setSelectedIndexes([]); onAnyChange(); };
  const handleFile = async (file) => {
    if (!file || editor.disabled) return;
    const current = editor.capture(); const version = ++inputVersion.current;
    try { await attachments.preserve(file); if (!current() || version !== inputVersion.current) return; const text = await file.text(); if (current() && version === inputVersion.current) { setCsvText(text); setPreview(null); setSelectedIndexes([]); onAnyChange(); } }
    catch { if (current()) editor.setError("The CSV file could not be read. Select it again or paste its text."); }
  };
  const doPreview = async () => {
    if (previewGate.current || editor.disabled || oversized) return;
    if (!csvText.trim()) { editor.setError("Paste or upload a CSV first"); return; }
    previewGate.current = true; setPreviewing(true); const current = editor.capture(); const version = inputVersion.current;
    setPreview(null); setSelectedIndexes([]);
    try {
      const r = await api.post("/onboarding/csv-preview", { kind, csv_text: csvText, ...(editor.lastResult?.batch_id && !rowResults?.cancelled_at ? { retry_batch_id: editor.lastResult.batch_id } : {}) }, editor.requestConfig);
      if (current() && version === inputVersion.current) { setPreview(r.data); onAnyChange(); }
    } catch (e) { if (current()) editor.setError((typeof e?.response?.data?.detail === "string" ? e.response.data.detail : e?.response?.data?.detail?.message) || "CSV preview could not be loaded."); }
    finally { if (current()) { previewGate.current = false; setPreviewing(false); } }
  };
  const doCommit = async () => {
    if (editor.disabled || previewing || oversized || !preview?.rows?.length || !preview.source_version || !selectedIndexes.length
      || selectedIndexes.some(index => preview.row_reviews?.[index]?.status !== "ready")) return;
    await editor.submit({ kind, rows: preview.rows, reviewed: true, selected_indexes: selectedIndexes, ...(preview.retry_batch_id ? { retry_batch_id: preview.retry_batch_id, retry_indexes: preview.retry_indexes } : {}) }, preview.source_version);
  };
  const downloadTemplate = async () => {
    if (editor.locked) return;
    const current = editor.capture();
    try {
      const r = await api.get(`/onboarding/csv-template?kind=${encodeURIComponent(kind)}`, editor.requestConfig);
      if (!current()) return;
      const blob = new Blob([r.data.text], { type: "text/csv" });
      const url = URL.createObjectURL(blob); const a = document.createElement("a");
      a.href = url; a.download = r.data.filename; a.click(); URL.revokeObjectURL(url);
    } catch { if (current()) editor.setError("The CSV template could not be downloaded."); }
  };

  const resultsRef = useRef(null); resultsRef.current = editor;
  const loadRowResults = async () => {
    const active = resultsRef.current; const current = active.capture(); const generation = ++resultGeneration.current;
    const path = active.pendingAttempt?.request_id
      ? `/onboarding/csv-command-results/${kind}/${encodeURIComponent(active.pendingAttempt.request_id)}`
      : active.lastResult?.batch_id ? `/onboarding/csv-results/${kind}/${active.lastResult.batch_id}` : null;
    if (!path || active.locked) return;
    try { const response = await api.get(path, active.requestConfig); if (current() && generation === resultGeneration.current) setRowResults(response.data); }
    catch { if (current() && generation === resultGeneration.current) active.setError("Import row results are temporarily unavailable. Keep this draft; do not repeat the full import."); }
  };
  useEffect(() => {
    resultGeneration.current += 1; setRowResults(null);
    if (editor.lastResult?.batch_id || editor.pendingAttempt?.request_id) loadRowResults();
    return () => { resultGeneration.current += 1; };
    // References are content-free; current scope is rechecked by the loader.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editor.lastResult?.batch_id, editor.pendingAttempt?.request_id]);
  // FF-05-R012: stop what this import has not started; rows already saved keep their results.
  const cancelRest = async () => {
    const active = resultsRef.current; const current = active.capture(); const generation = ++resultGeneration.current;
    if (!active.lastResult?.batch_id || active.locked) return;
    try {
      const response = await api.post(`/onboarding/csv-results/${kind}/${active.lastResult.batch_id}/cancel`, {}, active.requestConfig);
      if (current() && generation === resultGeneration.current) setRowResults(response.data);
    } catch { if (current() && generation === resultGeneration.current) active.setError("The import could not be cancelled just now. Check its row results and try again."); }
  };
  const restoreFile = async id => {
    const current = editor.capture(); const version = ++inputVersion.current;
    try { const file = await attachments.restore(id); const text = await file.text(); if (current() && version === inputVersion.current) changeText(text); }
    catch { if (current()) editor.setError("The retained file could not be opened. Your current input is unchanged."); }
  };

  const summary = preview?.review_summary;
  // The status is carried by its word. On this card (equine-card's near-white gradient paints over the soft colour)
  // sage and lilac text measured 2.7 and 2.0:1, so ready and held are ink; warnings and errors keep clay (5.0:1).
  const tone = { ready: "text-equine-ink", warning: "text-equine-clay font-semibold", hold: "text-equine-ink", error: "text-equine-clay font-semibold" };
  const wording = { ready: "ready", warning: "duplicate?", hold: "held", error: "error" };

  return (
    <div data-testid={`${kind}-csv-panel`}>
      <OperationalRecoveryStatus editor={editor} />
      <div className="flex gap-2 justify-end mb-3">
        <button onClick={downloadTemplate} data-testid={`${kind}-csv-template`} className="btn-secondary !py-1.5 !px-3 text-sm inline-flex items-center gap-1.5">
          <Download className="w-3.5 h-3.5" /> Template
        </button>
        <button disabled={editor.locked} onClick={() => setCsvOpen(!csvOpen)} data-testid={`${kind}-csv-toggle`} className="btn-primary !py-1.5 !px-3 text-sm inline-flex items-center gap-1.5">
          <Upload className="w-3.5 h-3.5" /> {csvOpen ? "Close" : "CSV Import"}
        </button>
      </div>

      {(editor.lastResult || rowResults) && <div className="mb-3 rounded-lg border p-3" data-testid={`${kind}-csv-results`}>
        <p>Import results: {(rowResults || editor.lastResult).created || 0} created · {(rowResults || editor.lastResult).skipped || 0} skipped · {(rowResults || editor.lastResult).held || 0} held · {(rowResults || editor.lastResult).errors || 0} invalid · {(rowResults || editor.lastResult).pending || 0} uncertain · {(rowResults || editor.lastResult).not_started || 0} not started{(rowResults || editor.lastResult).cancelled ? ` · ${(rowResults || editor.lastResult).cancelled} cancelled` : ""}</p>
        {(rowResults || editor.lastResult).cancelled_at && <p className="text-sm" data-testid={`${kind}-csv-cancelled`}>The rest of this import was cancelled. Saved rows keep their results; cancelled rows were never started.</p>}
        <button type="button" className="btn-secondary" onClick={loadRowResults} disabled={editor.locked}>Check Row Results</button>
        {editor.lastResult?.batch_id && !(rowResults || editor.lastResult).cancelled_at && ["errors", "not_started"].some(key => (rowResults || editor.lastResult)[key] > 0) && <button type="button" className="btn-secondary ml-2" disabled={editor.disabled} data-testid={`${kind}-csv-cancel`} onClick={cancelRest}>Cancel the Rest of This Import</button>}
        {editor.lastResult && ((rowResults || editor.lastResult).cancelled_at ? !((rowResults || editor.lastResult).pending > 0) : !["held", "errors", "pending", "not_started"].some(key => (rowResults || editor.lastResult)[key] > 0)) && <button type="button" className="btn-secondary ml-2" disabled={editor.disabled} data-testid={`${kind}-csv-start-another`} onClick={async () => { if (await editor.startNewImport({ cancelled: Boolean((rowResults || editor.lastResult).cancelled_at) })) { resultGeneration.current += 1; setRowResults(null); setPreview(null); setCsvOpen(true); } }}>Start Another Import</button>}
        <div className="max-h-40 overflow-auto">{rowResults?.rows?.map(row => <p key={row.index}>Row {(rowResults.source_indexes?.[row.index] ?? row.index) + 1}: {row.state.replace("_", " ")}{row.record_id ? " · record saved" : ""}{row.selected === false ? " · not selected" : ""}</p>)}</div>
        <p className="text-sm">Keep the original row order when correcting invalid rows. A new preview includes only invalid or untouched rows; successful, held and uncertain rows are excluded.</p>
      </div>}
      {attachments.error && <p role="alert">{attachments.error}</p>}
      {attachments.files.map(file => <button key={file.attachment_id} type="button" className="btn-secondary mb-2" disabled={editor.disabled || attachments.busy} onClick={() => restoreFile(file.attachment_id)}>Open Retained File: {file.name}</button>)}
      {csvOpen && (
        <Card hover={false} className="!bg-equine-soft mb-5 border-equine-steel/40">
          <div className="flex items-center gap-3 mb-3">
            <Upload strokeWidth={1.4} className="text-equine-lilac" />
            <div className="font-display text-xl">Bulk Import {inTitle(noun)} via CSV</div>
          </div>
          <div className="text-sm text-equine-inkMuted mb-3">
            Drag &amp; drop a .csv file or paste content. Headers should match the downloadable template. Loaded text and original file bytes are retained privately. Preview approval must be given again. Records are created only after a fresh preview and your import confirmation.
          </div>
          {oversized && <p role="alert" className="text-equine-clay mb-3">This CSV is too large for protected recovery. Keep this page open and split it into smaller files; this text cannot be safely retained or imported here.</p>}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <input
                type="file" accept=".csv,text/csv" disabled={editor.disabled || !attachments.ready || attachments.busy}
                ref={fileRef}
                data-testid={`${kind}-csv-file`}
                onChange={(e) => handleFile(e.target.files?.[0])}
                className="block w-full text-sm text-equine-inkMuted file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border file:border-equine-graphite file:bg-equine-card file:text-equine-ink hover:file:bg-equine-tertiary file:cursor-pointer cursor-pointer"
              />
              <textarea
                value={csvText} disabled={editor.disabled} onChange={(e) => changeText(e.target.value)}
                placeholder="…or paste CSV text here"
                rows={6}
                data-testid={`${kind}-csv-text`}
                className="mt-3 w-full bg-equine-card border border-equine-graphite/60 rounded-lg px-3 py-2 text-sm font-mono text-equine-inkMuted placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none"
              />
            </div>
            <div>
              {preview ? (
                <div>
                  <div className="flex items-center justify-between mb-2 gap-2 flex-wrap">
                    <div className="label-eyebrow">Preview · {preview.count} rows</div>
                    {summary && (
                      <div className="text-sm text-equine-inkMuted" data-testid={`${kind}-csv-summary`}>
                        {summary.ready} ready
                        {summary.warnings ? ` · ${summary.warnings} duplicate${summary.warnings > 1 ? "s" : ""}` : ""}
                        {summary.holds ? ` · ${summary.holds} held` : ""}
                        {summary.errors ? ` · ${summary.errors} error${summary.errors > 1 ? "s" : ""}` : ""}
                      </div>
                    )}
                  </div>
                  {preview.note && <div className="text-sm text-equine-inkMuted mb-2">{preview.note}</div>}
                  <div className="max-h-56 overflow-y-auto scrollbar-luxe rounded-lg border border-equine-graphite/40 divide-y divide-equine-graphite/30">
                    {preview.rows.map((r, i) => {
                      const review = preview.row_reviews?.[i];
                      const status = review?.status || "unknown";
                      return (
                        <div key={i} className="px-3 py-1.5 text-sm" data-testid={`${kind}-csv-row-${i + 1}`} data-status={status}>
                          <div className="flex items-center gap-2">
                            <input type="checkbox" aria-label={`Select row ${(preview.source_indexes?.[i] ?? i) + 1}: ${review?.display || r.name || r.full_name || "Missing identifier"}`}
                              data-testid={`${kind}-csv-select-${i + 1}`} checked={selectedIndexes.includes(i)}
                              disabled={editor.disabled || previewing || status !== "ready"}
                              onChange={event => { const checked = event.target.checked; setSelectedIndexes(current => checked ? [...current, i].sort((a, b) => a - b) : current.filter(index => index !== i)); }} />
                            <span className={`shrink-0 w-[104px] uppercase tracking-[0.04em] text-sm ${tone[status]}`}>{wording[status]}</span>
                            <span className="truncate text-equine-ink">
                              {review?.display || r.name || r.full_name || r.email || JSON.stringify(r).slice(0, 60)}
                            </span>
                          </div>
                          {review?.messages?.length > 0 && (
                            <div className="pl-[133px] text-sm text-equine-inkMuted">{review.messages.join(" ")}</div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  {(summary?.errors > 0 || summary?.warnings > 0 || summary?.holds > 0) && (
                    <div className="mt-2 text-sm text-equine-clay inline-flex items-center gap-1" data-testid={`${kind}-csv-blocked`}>
                      <AlertTriangle className="w-3 h-3 text-equine-clay" />
                      Only ready rows can be selected. Other rows remain unresolved or skipped in the itemized results; correct them and preview again when appropriate.
                    </div>
                  )}
                  {preview.dry_run && <DryRunStatement kind={kind} dryRun={preview.dry_run} />}
                  <button
                    onClick={doCommit}
                    disabled={editor.disabled || previewing || oversized || !selectedIndexes.length || !preview.source_version}
                    data-testid={`${kind}-csv-commit`}
                    className="btn-primary w-full mt-3 inline-flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {editor.busy ? "Importing…" : `Import ${selectedIndexes.length} Selected ${inTitle(noun)}`}
                  </button>
                </div>
              ) : (
                <button onClick={doPreview} disabled={previewing || editor.disabled || oversized} data-testid={`${kind}-csv-preview`} className="btn-secondary w-full">
                  {previewing ? "Parsing…" : "Preview Import"}
                </button>
              )}
            </div>
          </div>
        </Card>
      )}
    </div>
  );
};

/**
 * FF-05-R003: before the import, what it will do: where the records go, which column fills which field,
 * who may import, what else happens, and that there is no bulk undo.
 */
const DryRunStatement = ({ kind, dryRun }) => {
  const { destination = {}, mapping = [], ignored_columns: ignored = [], absent_fields: absent = [],
    permission = {}, side_effects: effects = [], constraints = {} } = dryRun;
  const used = mapping.filter((m) => m.field);
  return (
    <div className="mt-3 rounded-lg border border-equine-graphite/40 px-3 py-2 text-sm text-equine-inkMuted space-y-1.5" data-testid={`${kind}-csv-dry-run`}>
      <div data-testid={`${kind}-csv-destination`}>
        <span className="label-eyebrow mr-1">Goes to</span>
        {destination.record_type} in {destination.barn_name || "this barn"}
      </div>
      <div data-testid={`${kind}-csv-mapping`}>
        <span className="label-eyebrow mr-1">Columns</span>
        {used.length ? used.map((m) => (m.column === m.field ? m.column : `${m.column} → ${m.field}`)).join(", ") : "none recognized"}
        {ignored.length > 0 && <span className="text-equine-clay"> · ignored: {ignored.join(", ")}</span>}
        {absent.length > 0 && <span className="text-equine-inkMuted"> · not in file: {absent.join(", ")}</span>}
      </div>
      <div data-testid={`${kind}-csv-permission`}>
        <span className="label-eyebrow mr-1">Who may import</span>{permission.who_may_commit}
      </div>
      {effects.length > 0 && (
        <ul className="list-disc pl-4" data-testid={`${kind}-csv-effects`}>{effects.map((e) => <li key={e}>{e}</li>)}</ul>
      )}
      {constraints.statement && <div className="text-equine-inkMuted" data-testid={`${kind}-csv-constraints`}>{constraints.statement}</div>}
    </div>
  );
};

/**
 * Records-with-CSV step — owners, horses and riders: the import panel above
 * an individual add form and the roster.
 */
const RecordsWithCsvStep = ({ kind, endpoint, displayKey, fields, intro, noCsv, onAnyChange }) => {
  const [items, setItems] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [form, setForm] = useState({});
  const loadRef = useRef(null);
  const editor = useOperationalRecovery({ adapter: "onboarding_records", subjectId: kind, action: kind,
    form, setForm, emptyForm: {}, label: `${kind} record`,
    onLock: () => { setItems([]); setLoaded(false); }, onSuccess: async () => { await loadRef.current?.(); toast.success("Added"); },
  });
  const { capture, requestConfig } = editor;
  const load = useCallback(async () => {
    const current = capture();
    try { const r = await api.get(endpoint, requestConfig); if (current()) { setItems(r.data); setLoaded(true); } }
    catch { if (current()) { setLoaded(false); editor.setError("The current roster could not be loaded."); } }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [endpoint, capture, requestConfig]);
  loadRef.current = load;
  useEffect(() => { load(); }, [load]);
  const submit = async (e) => {
    e.preventDefault(); const payload = {};
    for (const f of fields) {
      const value = form[f.key];
      if (f.required && !value?.trim?.()) { editor.setError(`${f.label} is required`); return; }
      if (value === undefined || value === "") continue;
      if (f.type === "number") {
        if (!Number.isFinite(Number(value))) { editor.setError(`${f.label} must be a number`); return; }
        payload[f.key] = Number(value);
      } else payload[f.key] = value;
    }
    await editor.submit(payload);
  };

  return (
    <div data-testid={`step-${kind}`}>
      <p className="text-equine-inkMuted text-[15px] mb-4">{intro}</p>
      {!noCsv && <CsvImportPanel kind={kind} onImported={load} onAnyChange={onAnyChange} />}

      <OperationalRecoveryStatus editor={editor} />
      <form onSubmit={submit} className="mb-6">
        <fieldset disabled={editor.disabled} className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {fields.map((f) => f.kind === "select" ? (
          <Select
            key={f.key}
            label={f.label}
            value={form[f.key] || ""}
            onChange={(v) => { setForm({ ...form, [f.key]: v }); onAnyChange(); }}
            options={f.opts.map((o) => (typeof o === "string" ? { v: o, l: o.replace("_", " ") } : o))}
            testid={`${kind}-${f.key}`}
          />
        ) : (
          <Field
            key={f.key}
            label={f.label}
            type={f.type === "number" ? "text" : f.type}
            inputMode={f.type === "number" ? "decimal" : undefined}
            placeholder={f.placeholder}
            value={form[f.key] || ""}
            onChange={(v) => { setForm({ ...form, [f.key]: v }); onAnyChange(); }}
            testid={`${kind}-${f.key}`}
          />
        ))}
        <div className="md:col-span-2">
          <button disabled={editor.disabled} className="btn-primary inline-flex items-center gap-2" data-testid={`${kind}-add`}>
            <Plus className="w-4 h-4" /> {editor.busy ? "Adding…" : `Add ${inTitle(kind.slice(0, -1))}`}
          </button>
        </div>
        </fieldset>
      </form>

      <div className="label-eyebrow mb-2">Roster · {loaded ? items.length : "unavailable"}</div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
        {loaded && items.length === 0 && (
          <div className="text-equine-inkMuted text-sm py-4 md:col-span-2">No records yet.</div>
        )}
        {items.map((it) => (
          <div key={it.id} className="px-4 py-2.5 rounded-lg bg-equine-soft border border-equine-graphite/40 text-equine-inkMuted text-[15px]">
            {it[displayKey]}
          </div>
        ))}
      </div>
    </div>
  );
};

// ─────────── Convenience wrappers for each record type ───────────

export const OwnersStep = ({ onAnyChange }) => (
  <RecordsWithCsvStep
    kind="owners" endpoint="/owners" displayKey="full_name" onAnyChange={onAnyChange}
    intro="Add your boarding/training clients. Or import a roster via CSV in seconds."
    fields={[
      { key: "full_name", label: "Full name", required: true, placeholder: "Owner name" },
      { key: "email", label: "Email", type: "email", placeholder: "owner@your-domain.com" },
      { key: "phone", label: "Phone", placeholder: "Phone number" },
      { key: "emergency_contact", label: "Emergency contact" },
      { key: "billing_preferences", label: "Billing preference", kind: "select",
        opts: ["monthly_card", "monthly_ach", "invoice_check", "wire"] },
    ]}
  />
);

export const HorsesStep = ({ onAnyChange }) => {
  const navigate = useNavigate();
  // FD-2026-10-02-43: management names the owner as a horse is added.
  const [ownerOptions, setOwnerOptions] = useState([]);
  const [ownerState, setOwnerState] = useState("loading");
  const { user, capture, requestConfig, locked } = useOperationalContext(() => { setOwnerOptions([]); setOwnerState("locked"); });
  const loadOwners = useCallback(async () => {
    const current = capture(); setOwnerState("loading");
    try { const r = await api.get("/horses/owner-options", requestConfig);
      if (current()) { const options = Array.isArray(r.data) ? r.data : []; setOwnerOptions(options); setOwnerState(options.length ? "loaded" : "empty"); }
    } catch { if (current()) { setOwnerOptions([]); setOwnerState("error"); } }
  }, [capture, requestConfig]);
  useEffect(() => { loadOwners(); }, [loadOwners]);
  const turnoutCaps = useNewHorseTurnout();  // C72/C73: who sets location; whether the owner is asked about authority
  if (locked) return <p>Sign in again and reopen this form to continue.</p>;
  return (<>
  {user?.role !== "horse_owner" && ownerState !== "loaded" && <div role="status" className="mb-4 space-y-2 text-sm">
    <p>{ownerState === "loading" ? "Loading authorized horse owners…" : ownerState === "error" ? "Horse owners could not be loaded. Your unfinished input is retained; retry before adding the horse." : "Add a horse owner before adding a horse to this facility."}</p>
    <button type="button" className="btn-secondary" onClick={loadOwners} disabled={ownerState === "loading"}>Retry Owner List</button>
    <a className="underline ml-3" href="/setup/facility?step=owners" onClick={event => { event.preventDefault(); requestRecoveryLeave(() => navigate("/setup/facility?step=owners")); }}>Open Owner Setup</a>
  </div>}
  <RecordsWithCsvStep
    kind="horses" endpoint="/horses" displayKey="name" onAnyChange={onAnyChange}
    intro="Each horse needs a profile and an owner. Add manually for full detail, or upload a CSV for fast bulk import."
    fields={newHorseFields([
      { key: "name", label: "Show name", required: true, placeholder: "Horse name" },
      ...(user?.role !== "horse_owner" || ownerOptions.length ? [{ key: "owner_id", label: "Owner", kind: "select", required: true, opts: ownerOptions.map((o) => ({ v: o.id, l: o.label })) }] : []),
      { key: "barn_name", label: "Barn name", placeholder: "Barn name" },
      { key: "breed", label: "Breed", placeholder: "Breed" },
      { key: "age", label: "Age", type: "number" },
      { key: "color", label: "Color" },
      { key: "height_hands", label: "Height (hh)", type: "number" },
      { key: "discipline", label: "Discipline", placeholder: "Discipline" },
      { key: "stall", label: "Stall / Location", placeholder: "Stall ID" },
      { key: "turnout_group", label: "Turnout group" },
      { key: "feed_plan", label: "Feed notes" },
    ], turnoutCaps)}
  />
  </>);
};

export const RidersStep = ({ onAnyChange }) => (
  <RecordsWithCsvStep
    kind="riders" endpoint="/riders" displayKey="full_name" onAnyChange={onAnyChange}
    intro="Track riders and their development goals. CSV import creates adult riders only; anyone under 18 or without an age is held so you can add them with a guardian link."
    fields={[
      { key: "full_name", label: "Rider name", required: true },
      { key: "age", label: "Age", type: "number" },
      { key: "skill_level", label: "Skill level", kind: "select", opts: ["beginner", "intermediate", "advanced"] },
      { key: "goals", label: "Goals / competition focus" },
      { key: "emergency_contact", label: "Emergency contact" },
    ]}
  />
);

export default RecordsWithCsvStep;
