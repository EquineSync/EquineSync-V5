import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, track } from "../../lib/api";
import { toast } from "sonner";
import { Card } from "../Primitives";
import { Plus, Trash2, Upload, Download, AlertTriangle } from "lucide-react";
import { Field, Select } from "./FormPrimitives";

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
  const [committing, setCommitting] = useState(false);
  const fileRef = useRef();
  const noun = label || kind.replace(/_/g, " ");

  const handleFile = async (file) => {
    if (!file) return;
    const text = await file.text();
    setCsvText(text);
    setPreview(null);
  };

  const doPreview = async () => {
    if (!csvText.trim()) { toast.error("Paste or upload a CSV first"); return; }
    setPreviewing(true);
    try {
      const r = await api.post("/onboarding/csv-preview", { kind, csv_text: csvText });
      setPreview(r.data);
      onAnyChange();
    } catch (e) {
      const detail = e?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : detail?.message || "CSV parse failed");
    } finally {
      setPreviewing(false);
    }
  };

  const doCommit = async () => {
    if (!preview?.rows?.length || preview.commit_allowed === false) return;
    setCommitting(true);
    try {
      const r = await api.post("/onboarding/csv-commit", { kind, rows: preview.rows, reviewed: true });
      const parts = [`Imported ${r.data.created} ${noun}`];
      if (r.data.skipped) parts.push(`${r.data.skipped} skipped (duplicates)`);
      if (r.data.held) parts.push(`${r.data.held} held for guardian review`);
      toast.success(parts.join(" · "));
      track("onboarding.csv_imported", { kind, created: r.data.created, skipped: r.data.skipped, held: r.data.held || 0 });
      setCsvOpen(false); setCsvText(""); setPreview(null);
      onImported?.(r.data);
    } catch (e) {
      const detail = e?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : detail?.message || "Import failed");
    } finally {
      setCommitting(false);
    }
  };

  const downloadTemplate = async () => {
    const r = await api.get(`/onboarding/csv-template?kind=${kind}`);
    const blob = new Blob([r.data.text], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = r.data.filename; a.click();
    URL.revokeObjectURL(url);
  };

  const summary = preview?.review_summary;
  const tone = { ready: "text-equine-sage", warning: "text-equine-amber", hold: "text-equine-lilac", error: "text-equine-clay" };
  const wording = { ready: "ready", warning: "duplicate?", hold: "held", error: "error" };

  return (
    <div data-testid={`${kind}-csv-panel`}>
      <div className="flex gap-2 justify-end mb-3">
        <button onClick={downloadTemplate} data-testid={`${kind}-csv-template`} className="btn-secondary !py-1.5 !px-3 text-[12px] inline-flex items-center gap-1.5">
          <Download className="w-3.5 h-3.5" /> Template
        </button>
        <button onClick={() => setCsvOpen(!csvOpen)} data-testid={`${kind}-csv-toggle`} className="btn-primary !py-1.5 !px-3 text-[12px] inline-flex items-center gap-1.5">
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
            Drag &amp; drop a .csv file or paste content. Headers should match the downloadable template. Nothing is saved until you review the preview and click import.
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <input
                type="file" accept=".csv,text/csv"
                ref={fileRef}
                data-testid={`${kind}-csv-file`}
                onChange={(e) => handleFile(e.target.files?.[0])}
                className="block w-full text-[12.5px] text-equine-silver/80 file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border file:border-equine-graphite file:bg-equine-card file:text-equine-ivory hover:file:bg-equine-tertiary file:cursor-pointer cursor-pointer"
              />
              <textarea
                value={csvText} onChange={(e) => { setCsvText(e.target.value); setPreview(null); }}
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
                    disabled={committing || preview.commit_allowed === false}
                    data-testid={`${kind}-csv-commit`}
                    className="btn-primary w-full mt-3 inline-flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {committing ? "Importing…" : `Import ${(summary?.ready || 0) + (summary?.warnings || 0)} ${noun}`}
                  </button>
                </div>
              ) : (
                <button onClick={doPreview} disabled={previewing} data-testid={`${kind}-csv-preview`} className="btn-secondary w-full">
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
  const [form, setForm] = useState({});
  const [saving, setSaving] = useState(false);

  const load = useCallback(() => api.get(endpoint).then((r) => setItems(r.data)), [endpoint]);
  useEffect(() => { load(); }, [load]);

  const submit = async (e) => {
    e.preventDefault();
    for (const f of fields) {
      if (f.required && !form[f.key]) { toast.error(`${f.label} required`); return; }
    }
    setSaving(true);
    try {
      const payload = { ...form };
      fields.forEach((f) => {
        if (f.type === "number" && payload[f.key] !== "") payload[f.key] = Number(payload[f.key]);
      });
      await api.post(endpoint, payload);
      setForm({}); load();
      toast.success("Added");
    } catch {
      toast.error("Failed");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div data-testid={`step-${kind}`}>
      <p className="text-equine-silver/70 text-[14px] mb-4">{intro}</p>
      {!noCsv && <CsvImportPanel kind={kind} onImported={load} onAnyChange={onAnyChange} />}

      <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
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
            type={f.type}
            placeholder={f.placeholder}
            value={form[f.key] || ""}
            onChange={(v) => { setForm({ ...form, [f.key]: v }); onAnyChange(); }}
            testid={`${kind}-${f.key}`}
          />
        ))}
        <div className="md:col-span-2">
          <button disabled={saving} className="btn-primary inline-flex items-center gap-2" data-testid={`${kind}-add`}>
            <Plus className="w-4 h-4" /> {saving ? "Adding…" : `Add ${kind.slice(0, -1)}`}
          </button>
        </div>
      </form>

      <div className="label-eyebrow mb-2">Roster · {items.length}</div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
        {items.length === 0 && (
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
      { key: "waiver_signed", label: "Liability waiver signed", kind: "select", opts: ["yes", "no"] },
    ]}
  />
);

export const HorsesStep = ({ onAnyChange }) => {
  // FD-2026-10-02-43: management names the owner as a horse is added.
  const [ownerOptions, setOwnerOptions] = useState([]);
  useEffect(() => {
    api.get("/horses/owner-options")
      .then((r) => setOwnerOptions(Array.isArray(r.data) ? r.data : []))
      .catch(() => setOwnerOptions([]));
  }, []);
  return (
  <RecordsWithCsvStep
    kind="horses" endpoint="/horses" displayKey="name" onAnyChange={onAnyChange}
    intro="Each horse needs a profile and an owner. Add manually for elite-care detail, or upload a CSV for fast bulk import."
    fields={[
      { key: "name", label: "Show name", required: true, placeholder: "Horse name" },
      ...(ownerOptions.length ? [{ key: "owner_id", label: "Owner", kind: "select", required: true, opts: ownerOptions.map((o) => ({ v: o.id, l: o.label })) }] : []),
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
  );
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
