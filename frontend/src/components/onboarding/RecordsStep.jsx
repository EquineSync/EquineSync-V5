import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, track } from "../../lib/api";
import { toast } from "sonner";
import { Card } from "../Primitives";
import { Plus, Upload, Download, AlertTriangle } from "lucide-react";
import { Field, Select } from "./FormPrimitives";
import useOperationalRecovery, { useOperationalContext } from "../../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "./OperationalRecoveryStatus";
import { requestRecoveryLeave } from "../../lib/recoveryLifecycle";

/**
 * CsvImportPanel — paste-or-upload, preview, then commit. Shared by every
 * onboarding step that accepts a CSV and by the Bulk import page.
 *
 * The API classifies each row: ready, warning (possible duplicate, skipped at
 * commit if still one), hold (never written by import; riders needing guardian
 * review) or error (blocks the commit). Nothing is written until the person
 * clicks the import button, which sends `reviewed: true`.
 */
export const CsvImportPanel = ({ kind, label, onImported, onAnyChange = () => {}, defaultOpen = false }) => {
  const [csvOpen, setCsvOpen] = useState(defaultOpen);
  const [csvText, setCsvText] = useState("");
  const [preview, setPreview] = useState(null);
  const [previewing, setPreviewing] = useState(false);
  const fileRef = useRef();
  const previewGate = useRef(false);
  const inputVersion = useRef(0);
  const noun = label || kind.replace(/_/g, " ");
  const editor = useOperationalRecovery({ adapter: "onboarding_csv", subjectId: kind, action: `csv-${kind}`,
    form: csvText, setForm: setCsvText, emptyForm: "", csv: true, label: `${noun} CSV import`,
    retainOnSuccess: result => result.held > 0 || result.errors > 0,
    onRestore: () => { inputVersion.current += 1; setCsvOpen(true); setPreview(null); },
    onLock: () => { inputVersion.current += 1; setPreview(null); setPreviewing(false); if (fileRef.current) fileRef.current.value = ""; },
    onDiscard: () => { inputVersion.current += 1; setPreview(null); if (fileRef.current) fileRef.current.value = ""; },
    onSuccess: async (result) => {
      const parts = [`Imported ${result.created} ${noun}`];
      if (result.skipped) parts.push(`${result.skipped} skipped (duplicates)`);
      if (result.held) parts.push(`${result.held} held for guardian review`);
      if (result.errors) parts.push(`${result.errors} errors`);
      const unfinished = result.held > 0 || result.errors > 0;
      if (unfinished) editor.setError(`${parts.join(" · ")}. The original text is retained. Review the destination records and remove successfully imported rows from this text before a new preview. Some rows have no reliable duplicate identifier.`);
      else toast.success(parts.join(" · "));
      track("onboarding.csv_imported", { kind, created: result.created, skipped: result.skipped, held: result.held });
      setCsvOpen(unfinished); setPreview(null); if (fileRef.current) fileRef.current.value = "";
      await onImported?.(result);
    },
  });
  // Leave room for JSON, encryption and envelope overhead. Oversize input is
  // visible but cannot be submitted under a false recovery guarantee.
  const oversized = new Blob([JSON.stringify(csvText)]).size > 180 * 1024;
  const changeText = (text) => { inputVersion.current += 1; setCsvText(text); setPreview(null); onAnyChange(); };
  const handleFile = async (file) => {
    if (!file || editor.disabled) return;
    const current = editor.capture(); const version = ++inputVersion.current;
    try { const text = await file.text(); if (current() && version === inputVersion.current) { setCsvText(text); setPreview(null); onAnyChange(); } }
    catch { if (current()) editor.setError("The CSV file could not be read. Select it again or paste its text."); }
  };
  const doPreview = async () => {
    if (previewGate.current || editor.disabled || oversized) return;
    if (!csvText.trim()) { editor.setError("Paste or upload a CSV first"); return; }
    previewGate.current = true; setPreviewing(true); const current = editor.capture(); const version = inputVersion.current;
    try {
      const r = await api.post("/onboarding/csv-preview", { kind, csv_text: csvText }, editor.requestConfig);
      if (current() && version === inputVersion.current) { setPreview(r.data); onAnyChange(); }
    } catch (e) { if (current()) editor.setError(e?.response?.data?.detail?.message || "CSV preview could not be loaded."); }
    finally { if (current()) { previewGate.current = false; setPreviewing(false); } }
  };
  const doCommit = async () => {
    if (editor.disabled || oversized || !preview?.rows?.length || preview.commit_allowed === false || !preview.source_version) return;
    await editor.submit({ kind, rows: preview.rows, reviewed: true }, preview.source_version);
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

  const summary = preview?.review_summary;
  const tone = { ready: "text-equine-sage", warning: "text-equine-amber", hold: "text-equine-lilac", error: "text-equine-clay" };
  const wording = { ready: "ready", warning: "duplicate?", hold: "held", error: "error" };

  return (
    <div data-testid={`${kind}-csv-panel`}>
      <OperationalRecoveryStatus editor={editor} />
      <div className="flex gap-2 justify-end mb-3">
        <button onClick={downloadTemplate} data-testid={`${kind}-csv-template`} className="btn-secondary !py-1.5 !px-3 text-[12px] inline-flex items-center gap-1.5">
          <Download className="w-3.5 h-3.5" /> Template
        </button>
        <button disabled={editor.locked} onClick={() => setCsvOpen(!csvOpen)} data-testid={`${kind}-csv-toggle`} className="btn-primary !py-1.5 !px-3 text-[12px] inline-flex items-center gap-1.5">
          <Upload className="w-3.5 h-3.5" /> {csvOpen ? "Close" : "CSV import"}
        </button>
      </div>

      {csvOpen && (
        <Card hover={false} className="!bg-equine-soft mb-5 border-equine-steel/40">
          <div className="flex items-center gap-3 mb-3">
            <Upload strokeWidth={1.4} className="text-equine-lilac" />
            <div className="font-display text-xl">Bulk import {noun} via CSV</div>
          </div>
          <div className="text-[12.5px] text-equine-platinum/70 mb-3">
            Drag &amp; drop a .csv file or paste content. Headers should match the downloadable template. Loaded text is retained as a private draft; original file attachments and preview approval are not retained. Records are created only after a fresh preview and your import confirmation.
          </div>
          {oversized && <p role="alert" className="text-equine-clay mb-3">This CSV is too large for protected recovery. Keep this page open and split it into smaller files; this text cannot be safely retained or imported here.</p>}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <input
                type="file" accept=".csv,text/csv" disabled={editor.disabled}
                ref={fileRef}
                data-testid={`${kind}-csv-file`}
                onChange={(e) => handleFile(e.target.files?.[0])}
                className="block w-full text-[12.5px] text-equine-silver/80 file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border file:border-equine-graphite file:bg-equine-card file:text-equine-ivory hover:file:bg-equine-tertiary file:cursor-pointer cursor-pointer"
              />
              <textarea
                value={csvText} disabled={editor.disabled} onChange={(e) => changeText(e.target.value)}
                placeholder="…or paste CSV text here"
                rows={6}
                data-testid={`${kind}-csv-text`}
                className="mt-3 w-full bg-equine-card border border-equine-graphite/60 rounded-lg px-3 py-2 text-[12.5px] font-mono text-equine-silver focus:border-equine-lilac outline-none"
              />
            </div>
            <div>
              {preview ? (
                <div>
                  <div className="flex items-center justify-between mb-2 gap-2 flex-wrap">
                    <div className="label-eyebrow">Preview · {preview.count} rows</div>
                    {summary && (
                      <div className="text-[11px] text-equine-platinum/70" data-testid={`${kind}-csv-summary`}>
                        {summary.ready} ready
                        {summary.warnings ? ` · ${summary.warnings} duplicate${summary.warnings > 1 ? "s" : ""}` : ""}
                        {summary.holds ? ` · ${summary.holds} held` : ""}
                        {summary.errors ? ` · ${summary.errors} error${summary.errors > 1 ? "s" : ""}` : ""}
                      </div>
                    )}
                  </div>
                  {preview.note && <div className="text-[11.5px] text-equine-platinum/60 mb-2">{preview.note}</div>}
                  <div className="max-h-56 overflow-y-auto scrollbar-luxe rounded-lg border border-equine-graphite/40 divide-y divide-equine-graphite/30">
                    {preview.rows.map((r, i) => {
                      const review = preview.row_reviews?.[i];
                      const status = review?.status || "ready";
                      return (
                        <div key={i} className="px-3 py-1.5 text-[12px]" data-testid={`${kind}-csv-row-${i + 1}`} data-status={status}>
                          <div className="flex items-center gap-2">
                            <span className={`shrink-0 w-[70px] uppercase tracking-wide text-[10px] ${tone[status]}`}>{wording[status]}</span>
                            <span className="truncate text-equine-silver/90">
                              {review?.display || r.name || r.full_name || r.email || JSON.stringify(r).slice(0, 60)}
                            </span>
                          </div>
                          {review?.messages?.length > 0 && (
                            <div className="pl-[78px] text-[11px] text-equine-platinum/60">{review.messages.join(" ")}</div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  {preview.commit_allowed === false && (
                    <div className="mt-2 text-[11.5px] text-equine-amber inline-flex items-center gap-1" data-testid={`${kind}-csv-blocked`}>
                      <AlertTriangle className="w-3 h-3" />
                      {summary?.errors ? "Fix the error rows in your file and preview again." : "Nothing to import."}
                    </div>
                  )}
                  <button
                    onClick={doCommit}
                    disabled={editor.disabled || oversized || preview.commit_allowed === false || !preview.source_version}
                    data-testid={`${kind}-csv-commit`}
                    className="btn-primary w-full mt-3 inline-flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {editor.busy ? "Importing…" : `Import ${(summary?.ready || 0) + (summary?.warnings || 0)} ${noun}`}
                  </button>
                </div>
              ) : (
                <button onClick={doPreview} disabled={previewing || editor.disabled || oversized} data-testid={`${kind}-csv-preview`} className="btn-secondary w-full">
                  {previewing ? "Parsing…" : "Preview import"}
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
      <p className="text-equine-silver/70 text-[14px] mb-4">{intro}</p>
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
            <Plus className="w-4 h-4" /> {editor.busy ? "Adding…" : `Add ${kind.slice(0, -1)}`}
          </button>
        </div>
        </fieldset>
      </form>

      <div className="label-eyebrow mb-2">Roster · {loaded ? items.length : "unavailable"}</div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
        {loaded && items.length === 0 && (
          <div className="text-equine-platinum/60 text-sm py-4 md:col-span-2">No records yet.</div>
        )}
        {items.map((it) => (
          <div key={it.id} className="px-4 py-2.5 rounded-lg bg-equine-soft border border-equine-graphite/40 text-equine-silver text-[13.5px]">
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
  if (locked) return <p>Sign in again and reopen this form to continue.</p>;
  return (<>
  {user?.role !== "horse_owner" && ownerState !== "loaded" && <div role="status" className="mb-4 space-y-2 text-sm">
    <p>{ownerState === "loading" ? "Loading authorized horse owners…" : ownerState === "error" ? "Horse owners could not be loaded. Your unfinished input is retained; retry before adding the horse." : "Add a horse owner before adding a horse to this facility."}</p>
    <button type="button" className="btn-secondary" onClick={loadOwners} disabled={ownerState === "loading"}>Retry owner list</button>
    <a className="underline ml-3" href="/setup/facility?step=owners" onClick={event => { event.preventDefault(); requestRecoveryLeave(() => navigate("/setup/facility?step=owners")); }}>Open owner setup</a>
  </div>}
  <RecordsWithCsvStep
    kind="horses" endpoint="/horses" displayKey="name" onAnyChange={onAnyChange}
    intro="Each horse needs a profile and an owner. Add manually for elite-care detail, or upload a CSV for fast bulk import."
    fields={[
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
    ]}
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
