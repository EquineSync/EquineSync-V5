import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, CalendarClock, HeartPulse, Pill, Plus, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import { CorrectionHistory, CorrectionLabel } from "../components/ClinicalCorrection";

const FARrier_FIELDS = [
  { key: "horse_name", label: "Horse", required: true, placeholder: "Horse name" },
  { key: "farrier_name", label: "Farrier", placeholder: "Provider name" },
  { key: "scheduled_at", label: "Scheduled", placeholder: "YYYY-MM-DDTHH:MM:SS" },
  { key: "completed_at", label: "Completed", placeholder: "YYYY-MM-DDTHH:MM:SS" },
  { key: "service_type", label: "Service", kind: "select", opts: ["trim", "front_shoes", "full_set", "reset", "therapeutic"] },
  { key: "status", label: "Status", kind: "select", opts: ["scheduled", "complete", "missed", "follow_up"] },
  { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
];

const MED_FIELDS = [
  { key: "horse_name", label: "Horse", required: true, placeholder: "Horse name" },
  { key: "medication_name", label: "Medication", required: true, placeholder: "Medication name" },
  { key: "dosage", label: "Dosage", placeholder: "Dosage" },
  { key: "administered_at", label: "Administered", placeholder: "YYYY-MM-DDTHH:MM:SS" },
  { key: "administered_by", label: "Administered by", placeholder: "Staff name" },
  { key: "status", label: "Status", kind: "select", opts: ["scheduled", "administered", "missed", "held"] },
  { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
];

const INJURY_FIELDS = [
  { key: "horse_name", label: "Horse", required: true, placeholder: "Horse name" },
  { key: "case_title", label: "Case", required: true, placeholder: "Observation summary", full: true },
  { key: "severity", label: "Severity", kind: "select", opts: ["watch", "mild", "moderate", "urgent"] },
  { key: "observed_at", label: "Observed", placeholder: "YYYY-MM-DDTHH:MM:SS" },
  { key: "status", label: "Status", kind: "select", opts: ["open", "monitoring", "vet_called", "resolved"] },
  { key: "care_plan", label: "Care plan", kind: "textarea", rows: 3, full: true },
  { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
];

const STATUS_TONE = {
  scheduled: "info",
  complete: "success",
  administered: "success",
  missed: "urgent",
  held: "warning",
  follow_up: "warning",
  open: "info",
  monitoring: "warning",
  vet_called: "urgent",
  resolved: "success",
  watch: "info",
  mild: "warning",
  moderate: "warning",
  urgent: "critical",
};

const labelFor = (value) => String(value || "").replace(/_/g, " ");

// FF-10-R003 / founder C59: an entry with an outcome is a dose record. Changing or archiving it needs a reason; the
// server decides who may (whoever recorded it, within 24 hours, or barn management) and keeps every earlier version.
const DOSE_OUTCOMES = ["administered", "missed", "held"];
// As the server reads it: a status in any case or spacing, or a record that was a dose record before (recorder or
// corrections kept), even if it has since been set back to a plan.
const isDoseRecord = (record) => DOSE_OUTCOMES.includes(String((record.data || {}).status || "").trim().toLowerCase())
  || Boolean(record.recorded_by || record.recorded_at || (record.corrections || []).length);
const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const fmt = (value) => {
  if (!value) return "TBD";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
};

// FF-06-R008-A: what an injury case's history names its fields.
const CASE_FIELDS = [["horse_name", "Horse"], ["case_title", "Case"], ["severity", "Severity"], ["observed_at", "Observed"],
  ["status", "Status"], ["care_plan", "Care plan"], ["notes", "Notes"]];

export default function HealthCareLogs() {
  const [farrier, setFarrier] = useState([]);
  const [meds, setMeds] = useState([]);
  const [injuries, setInjuries] = useState([]);
  // FF-06-R008-A (lead ruling L4): with clinical corrections on, the server sends corrections_enabled. A case's change
  // is then a correction by whoever may make it (can_correct on each record), with a reason, from the version seen.
  const [injuryCorrections, setInjuryCorrections] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [sheet, setSheet] = useState(null);
  const [pending, setPending] = useState(null); // the id of a dose record whose archive waits for its reason

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [farrierRes, medsRes, injuryRes] = await Promise.all([
        api.get("/feature-modules/farrier-history"),
        api.get("/feature-modules/medication-logs"),
        api.get("/feature-modules/injury-tracking"),
      ]);
      setFarrier(farrierRes.data.records || []);
      setMeds(medsRes.data.records || []);
      setInjuries(injuryRes.data.records || []);
      setInjuryCorrections(injuryRes.data.corrections_enabled === true);
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load health care logs.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const stats = useMemo(() => ({
    farrierDue: farrier.filter((record) => ((record.data || {}).status || "scheduled") === "scheduled").length,
    medsOpen: meds.filter((record) => !["administered", "held"].includes((record.data || {}).status || "scheduled")).length,
    injuryOpen: injuries.filter((record) => !["resolved"].includes((record.data || {}).status || "open")).length,
  }), [farrier, meds, injuries]);

  const updateStatus = async (moduleKey, record, status) => {
    try {
      await api.patch(`/feature-modules/${moduleKey}/records/${record.id}`, { data: { status } });
      toast.success("Health log updated");
      setPending(null);
      load();
    } catch (err) {
      toast.error(refusalText(err, "Could not update health log"));
    }
  };

  const resolveCase = async (record, reason) => {
    try {
      await api.patch(`/feature-modules/injury-tracking/records/${record.id}`,
        { data: { status: "resolved" }, reason, seen_updated_at: record.updated_at });
      toast.success("Case resolved. The earlier version is kept in its history.");
      setPending(null);
      load();
    } catch (err) {
      toast.error(refusalText(err, "Could not update the case"));
    }
  };

  const archiveRecord = async (moduleKey, record, reason) => {
    try {
      await api.delete(`/feature-modules/${moduleKey}/records/${record.id}`, reason ? { data: { reason } } : undefined);
      toast.success("Archived");
      setPending(null);
      load();
    } catch (err) {
      toast.error(refusalText(err, "Could not archive health log"));
    }
  };

  const sheetConfig = {
    farrier: {
      title: "Add farrier record",
      fields: FARrier_FIELDS,
      endpoint: "/feature-modules/farrier-history/records",
      initialValues: { service_type: "trim", status: "scheduled" },
      testidPrefix: "farrier-history-add",
    },
    meds: {
      title: "Add medication log",
      fields: MED_FIELDS,
      endpoint: "/feature-modules/medication-logs/records",
      initialValues: { status: "administered", administered_at: new Date().toISOString().slice(0, 16) },
      testidPrefix: "medication-log-add",
    },
    injury: {
      title: "Add injury case",
      fields: INJURY_FIELDS,
      endpoint: "/feature-modules/injury-tracking/records",
      initialValues: { severity: "watch", status: "open", observed_at: new Date().toISOString().slice(0, 16) },
      testidPrefix: "injury-tracking-add",
    },
  }[sheet];

  return (
    <div data-testid="health-care-logs-page">
      <PageHeader
        eyebrow="Health"
        title="Health Care Logs"
        subtitle="Farrier history, medication administration, and injury or lameness tracking with audit-friendly records."
        action={
          <div className="flex items-center gap-3">
            <button onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="health-care-logs-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
            <button onClick={() => setSheet("injury")} className="btn-primary inline-flex items-center gap-2" data-testid="health-care-logs-add-injury">
              <Plus className="w-4 h-4" /> Add case
            </button>
          </div>
        }
      />

      <div className="grid grid-cols-3 gap-4 mb-6">
        <Metric label="Farrier scheduled" value={stats.farrierDue} />
        <Metric label="Med actions open" value={stats.medsOpen} />
        <Metric label="Active cases" value={stats.injuryOpen} />
      </div>

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading health care logs...</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Health care logs unavailable</div>
            <div className="text-[13px] text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-3 gap-5">
          <LogColumn
            title="Farrier"
            icon={CalendarClock}
            records={farrier}
            emptyText="No farrier records."
            onAdd={() => setSheet("farrier")}
            render={(record) => {
              const data = record.data || {};
              const status = data.status || "scheduled";
              return (
                <LogCard
                  key={record.id}
                  title={data.horse_name}
                  subtitle={`${data.farrier_name || "Farrier TBD"} - ${labelFor(data.service_type || "trim")}`}
                  meta={`Scheduled ${fmt(data.scheduled_at)}`}
                  status={status}
                  tone={status === "missed" ? "critical" : undefined}
                  notes={data.notes}
                  onPrimary={() => updateStatus("farrier-history", record, "complete")}
                  primaryLabel="Complete"
                  onArchive={() => archiveRecord("farrier-history", record)}
                />
              );
            }}
          />
          <LogColumn
            title="Medication Logs"
            icon={Pill}
            records={meds}
            emptyText="No medication administration logs."
            onAdd={() => setSheet("meds")}
            render={(record) => {
              const data = record.data || {};
              const status = data.status || "scheduled";
              const doseRecord = isDoseRecord(record);
              const asking = pending === record.id;
              return (
                <LogCard
                  key={record.id}
                  title={data.medication_name}
                  subtitle={`${data.horse_name} - ${data.dosage || "Dose TBD"}`}
                  meta={`${data.administered_by || "Staff TBD"} - ${fmt(data.administered_at)}`}
                  status={status}
                  notes={data.notes}
                  // Only a plan is marked administered here. A dose record isn't rewritten into another dose: a dose
                  // given later is a new entry (Add), and a wrong record is archived with its reason.
                  onPrimary={doseRecord ? null : () => updateStatus("medication-logs", record, "administered")}
                  primaryLabel="Administered"
                  onArchive={() => (doseRecord
                    ? setPending(record.id)
                    : archiveRecord("medication-logs", record))}
                  extra={(
                    <>
                      <DoseCorrections record={record} />
                      {asking && (
                        <CorrectionReason
                          recordId={record.id}
                          onCancel={() => setPending(null)}
                          onSubmit={(reason) => archiveRecord("medication-logs", record, reason)}
                        />
                      )}
                    </>
                  )}
                />
              );
            }}
          />
          <LogColumn
            title="Injury & Lameness"
            icon={HeartPulse}
            records={injuries}
            emptyText="No injury or lameness cases."
            onAdd={() => setSheet("injury")}
            render={(record) => {
              const data = record.data || {};
              const status = data.status || "open";
              const resolving = pending === `resolve:${record.id}`;
              const resolve = !injuryCorrections ? () => updateStatus("injury-tracking", record, "resolved")
                : record.can_correct && status !== "resolved" ? () => setPending(`resolve:${record.id}`) : null;
              return (
                <LogCard
                  key={record.id}
                  title={data.case_title}
                  subtitle={`${data.horse_name} - ${labelFor(data.severity || "watch")}`}
                  meta={`Observed ${fmt(data.observed_at)}`}
                  status={status}
                  urgent={data.severity === "urgent" && status !== "resolved"}
                  notes={data.care_plan || data.notes}
                  onPrimary={resolve}
                  primaryLabel="Resolve"
                  onArchive={() => archiveRecord("injury-tracking", record)}
                  extra={(
                    <>
                      <CorrectionLabel row={record} />
                      <CorrectionHistory row={record} fields={CASE_FIELDS} />
                      {resolving && (
                        <CorrectionReason
                          recordId={record.id}
                          question="Why is this case being resolved?"
                          note="The case keeps its earlier version, with your reason. Whoever recorded it, barn management or the horse's trainer may change it."
                          action="Resolve case"
                          onCancel={() => setPending(null)}
                          onSubmit={(reason) => resolveCase(record, reason)}
                        />
                      )}
                    </>
                  )}
                />
              );
            }}
          />
        </div>
      )}

      {sheetConfig && (
        <QuickAddSheet
          open={Boolean(sheet)}
          onClose={() => setSheet(null)}
          title={sheetConfig.title}
          eyebrow="Health"
          fields={sheetConfig.fields}
          endpoint={sheetConfig.endpoint}
          initialValues={sheetConfig.initialValues}
          transform={(form) => ({ data: form })}
          submitLabel="Save log"
          testidPrefix={sheetConfig.testidPrefix}
          onCreated={load}
        />
      )}
    </div>
  );
}

const Metric = ({ label, value }) => (
  <div className="rounded-lg border border-equine-hairline bg-white/70 p-4">
    <div className="label-eyebrow-muted mb-2">{label}</div>
    <div className="font-display text-4xl text-equine-ink leading-none">{value}</div>
  </div>
);

const LogColumn = ({ title, icon: Icon, records, emptyText, onAdd, render }) => (
  <Card hover={false}>
    <div className="flex items-center justify-between mb-4">
      <div className="flex items-center gap-2">
        <Icon className="w-4 h-4 text-equine-lilac" />
        <h2 className="font-display text-2xl text-equine-ink">{title}</h2>
      </div>
      <button type="button" onClick={onAdd} className="btn-secondary text-[12px] py-2 px-4">
        Add
      </button>
    </div>
    <div className="space-y-3">
      {records.length === 0 ? (
        <div className="rounded-xl border border-dashed border-equine-hairline bg-white/45 py-8 text-center text-[13px] text-equine-inkMuted">
          {emptyText}
        </div>
      ) : records.map(render)}
    </div>
  </Card>
);

// `tone` overrides the shared status map for one column; `urgent` adds a solid label for an urgent, unresolved case.
const LogCard = ({ title, subtitle, meta, status, tone, urgent, notes, onPrimary, primaryLabel, onArchive, extra }) => (
  <div className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-4">
    <div className="flex items-start justify-between gap-3 mb-2">
      <div className="min-w-0">
        <div className="font-display text-xl text-equine-ink truncate">{title}</div>
        <div className="text-[12.5px] text-equine-inkMuted">{subtitle}</div>
      </div>
      <div className="flex flex-wrap justify-end gap-1.5">
        {urgent && <StatusPill tone="urgent">urgent</StatusPill>}
        <StatusPill tone={tone || STATUS_TONE[status] || "info"}>{labelFor(status)}</StatusPill>
      </div>
    </div>
    <div className="text-[12px] text-equine-inkMuted">{meta}</div>
    {notes && <div className="text-[13px] text-equine-inkMuted mt-2">{notes}</div>}
    {extra}
    <div className="hairline mt-3 pt-3 flex items-center gap-2">
      {onPrimary && <button type="button" onClick={onPrimary} className="btn-primary text-[12px] py-2 px-4">{primaryLabel}</button>}
      <button type="button" onClick={onArchive} className="ml-auto text-[12px] text-equine-clay hover:text-equine-ink">Archive</button>
    </div>
  </div>
);

const changeText = (correction) => {
  if (correction.action === "archived") return "Archived";
  return Object.keys(correction.after || {}).map((key) => {
    const before = (correction.before || {})[key];
    const after = (correction.after || {})[key];
    return `${labelFor(key)}: ${before ?? "blank"} to ${after ?? "blank"}`;
  }).join("; ") || "Changed";
};

// Every correction stays readable, oldest first, so what was first recorded is never lost from view.
const DoseCorrections = ({ record }) => {
  const [open, setOpen] = useState(false);
  const corrections = Array.isArray(record.corrections) ? record.corrections : [];
  if (corrections.length === 0) return null;
  return (
    <div className="mt-2 text-[12.5px] text-equine-inkMuted" data-testid={`dose-corrections-${record.id}`}>
      <span>Corrected {corrections.length === 1 ? "once" : `${corrections.length} times`}</span>
      <button type="button" className="ml-2 underline min-h-11 sm:min-h-0" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        {open ? "Hide changes" : "Show changes"}
      </button>
      {open && (
        <ol className="mt-2 space-y-1.5 border-l border-equine-hairline pl-3">
          {corrections.map((c) => (
            <li key={c.id}>
              <div>{fmt(c.at)} · {changeText(c)}</div>
              <div>Reason: {c.reason}</div>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
};

const CorrectionReason = ({ recordId, onSubmit, onCancel, question = "Why is this dose record being archived?",
  note = "The record is kept with your reason. The person who recorded it may archive it within 24 hours; barn management may any time. A dose given later is a new entry.",
  action = "Archive record" }) => {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event) => {
    event.preventDefault();
    if (busy || !reason.trim()) return;
    setBusy(true);
    try { await onSubmit(reason.trim()); } finally { setBusy(false); }
  };
  return (
    <form onSubmit={submit} className="mt-3 space-y-2" data-testid={`dose-correction-form-${recordId}`}>
      <label className="block text-[12px] text-equine-ink">
        {question}
        <input value={reason} maxLength={500} disabled={busy} onChange={(e) => setReason(e.target.value)}
          className="mt-1 w-full bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink" />
      </label>
      <p className="text-[12px] text-equine-inkMuted">{note}</p>
      <div className="flex gap-2">
        <button className="btn-primary text-[12px] !py-1.5 !px-3 disabled:opacity-50" disabled={busy || !reason.trim()}>
          {action}
        </button>
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
};
