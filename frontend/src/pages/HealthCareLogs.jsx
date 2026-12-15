import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CalendarClock, HeartPulse, Pill, Plus, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { newRequestId, versionConfig } from "../lib/recordWrites";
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
// FF-10-R010: also said in a toast, so a screen reader hears it when the row's status appears.
const NOT_CONFIRMED = "Not confirmed: this change may already be saved. Use Check again on the entry.";
const GONE = "This entry is no longer in the list.";

const FIELDS_BY_MODULE = { "farrier-history": FARrier_FIELDS, "medication-logs": MED_FIELDS, "injury-tracking": INJURY_FIELDS };
const same = (a, b) => JSON.stringify(a === "" ? null : a ?? null) === JSON.stringify(b === "" ? null : b ?? null);

// FF-10-R010: the fields that differ between the entry the person acted on and the one saved since, named as the
// form names them, in the form's order.
export const changedFieldLabels = (moduleKey, mine, current) => {
  const before = mine || {};
  const after = current || {};
  const fields = FIELDS_BY_MODULE[moduleKey] || [];
  const known = fields.map((field) => field.key);
  const extra = [...new Set([...Object.keys(before), ...Object.keys(after)])].filter((key) => !known.includes(key));
  return [...known, ...extra]
    .filter((key) => !same(before[key], after[key]))
    .map((key) => fields.find((field) => field.key === key)?.label || labelFor(key));
};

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
  const [conflicts, setConflicts] = useState({}); // record id -> the fields changed since the person opened it
  const inFlight = useRef(new Set()); // record ids with a write on its way: a second tap sends nothing
  const [busyIds, setBusyIds] = useState(() => new Set());
  // FF-10-R010: a versioned write carries a request id. If its answer is lost on the way back, the write is held on
  // its row, not confirmed, and sent again exactly as it was, under the same id, so the server saves it at most once.
  const heldRef = useRef({}); // record id -> the write whose answer was lost
  const [held, setHeld] = useState({});
  const keepHeld = useCallback((recordId, attempt) => {
    const next = { ...heldRef.current };
    if (attempt) next[recordId] = attempt;
    else delete next[recordId];
    heldRef.current = next;
    setHeld(next);
  }, []);
  // An answer ends a hold only when it answers the held write itself. An answer to another write on the same row
  // (a refusal, say) leaves it held; a reload that shows the entry changed ends it (below).
  const answered = useCallback((recordId, attempt) => {
    if (heldRef.current[recordId]?.requestId === attempt.requestId) keepHeld(recordId, null);
  }, [keepHeld]);
  // A reload that shows an entry at another version than its held write was made from (or no longer shows it) ends
  // the hold: what happened is now on screen. One still at that version keeps it, as nothing has changed it yet.
  const endHoldsOvertaken = useCallback((rows) => {
    const versions = new Map(rows.map((row) => [row.id, row.record_version]));
    Object.entries(heldRef.current).forEach(([recordId, attempt]) => {
      if (versions.get(recordId) !== attempt.ifMatch) keepHeld(recordId, null);
    });
  }, [keepHeld]);

  // `quiet` reloads in place: the rows stay mounted, so a reason being typed on one of them is kept.
  const load = useCallback(async (options) => {
    const quiet = options?.quiet === true;
    if (!quiet) {
      setLoading(true);
      setError(null);
    }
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
      endHoldsOvertaken([...(farrierRes.data.records || []), ...(medsRes.data.records || []),
        ...(injuryRes.data.records || [])]);
    } catch (err) {
      // A quiet reload that fails leaves the rows (and anything typed on them) where they are, and says so.
      if (quiet) toast.error("Could not reload health care logs. What is shown may be out of date: use Refresh.");
      else setError(err?.response?.data?.detail || "Could not load health care logs.");
    } finally {
      setLoading(false);
    }
  }, [endHoldsOvertaken]);

  useEffect(() => { load(); }, [load]);

  const stats = useMemo(() => ({
    farrierDue: farrier.filter((record) => ((record.data || {}).status || "scheduled") === "scheduled").length,
    medsOpen: meds.filter((record) => !["administered", "held"].includes((record.data || {}).status || "scheduled")).length,
    injuryOpen: injuries.filter((record) => !["resolved"].includes((record.data || {}).status || "open")).length,
  }), [farrier, meds, injuries]);

  const settle = (recordId) => setConflicts((prev) => {
    if (!(recordId in prev)) return prev;
    const next = { ...prev };
    delete next[recordId];
    return next;
  });

  // FF-10-R010: a write names the version the person read. If the entry changed in between, nothing is saved: the
  // row keeps saying which fields changed, and the list reloads so the person acts on what is there now.
  const refused = (moduleKey, record, err, fallback) => {
    const detail = err?.response?.data?.detail;
    if (err?.response?.status === 409 && detail?.code === "record_changed" && detail.current) {
      setConflicts((prev) => ({ ...prev, [record.id]: changedFieldLabels(moduleKey, record.data, detail.current.data) }));
      load({ quiet: true });
      return;
    }
    if (err?.response?.status === 428 && detail?.code === "record_version_required") {
      toast.error("This list was out of date and has been refreshed. Check the entry and try again.");
      load({ quiet: true });
      return;
    }
    toast.error(refusalText(err, fallback));
  };

  // FF-10-R010: with versions on, a second tap would carry the version the first one replaced and read as someone
  // else's change. One write per entry at a time.
  const once = async (recordId, run) => {
    if (inFlight.current.has(recordId)) return;
    inFlight.current.add(recordId);
    setBusyIds(new Set(inFlight.current));
    try {
      await run();
    } finally {
      inFlight.current.delete(recordId);
      setBusyIds(new Set(inFlight.current));
    }
  };

  // The same action on the same version of a row whose answer was lost is the held write itself: same id.
  const attemptFor = (record, method, url, body, done, fallback) => {
    const version = versionConfig(record);
    if (!version) return { method, url, body, done, fallback }; // no version from the server: the call is as it always was
    const prior = heldRef.current[record.id];
    const same = prior && prior.method === method && prior.url === url && prior.ifMatch === record.record_version
      && JSON.stringify(prior.body ?? null) === JSON.stringify(body ?? null);
    const requestId = same ? prior.requestId : newRequestId();
    return { method, url, body, done, fallback, ifMatch: record.record_version, requestId,
      headers: { ...version.headers, "X-Editor-Request-ID": requestId } };
  };

  const send = (attempt) => {
    if (attempt.method === "patch") {
      return attempt.headers ? api.patch(attempt.url, attempt.body, { headers: attempt.headers }) : api.patch(attempt.url, attempt.body);
    }
    const config = { ...(attempt.headers ? { headers: attempt.headers } : {}), ...(attempt.body ? { data: attempt.body } : {}) };
    return api.delete(attempt.url, Object.keys(config).length ? config : undefined);
  };

  const write = (moduleKey, record, attempt) => once(record.id, async () => {
    // An archive held on this row, whose answer was lost, may be what archived it. Read before sending: a reload while
    // this write is in flight can end that hold.
    const archiveHeld = heldRef.current[record.id]?.method === "delete";
    try {
      await send(attempt);
    } catch (err) {
      if (err?.notSent) { // stopped before it was sent: nothing was written, and a held write stays as it was
        toast.error(err.message || attempt.fallback);
        return;
      }
      const status = err?.response?.status;
      if (attempt.requestId && (!err?.response || status >= 500)) {
        // No usable answer: it may be saved, so nothing reloads and the same write is kept.
        keepHeld(record.id, attempt);
        toast.error(NOT_CONFIRMED);
        return;
      }
      const code = err?.response?.data?.detail?.code;
      if (attempt.requestId && status === 409 && code === "record_request_pending") {
        toast.error(refusalText(err, "This change is not confirmed yet. Check again in a moment."));
        load({ quiet: true }); // still held, unless the entry now shows it changed
        return;
      }
      answered(record.id, attempt);
      if (attempt.requestId && status === 409 && code === "record_request_unconfirmed") {
        // It may have been saved: the entry as it is now is shown, and it is not called someone else's change.
        toast.error(refusalText(err, "This change may have been saved. Check the entry as it is now."));
        load({ quiet: true });
        return;
      }
      if (attempt.requestId && status === 404) {
        // The entry is gone or no longer shown: say so and show the list now. This request archived nothing (a 404),
        // but an archive held on this row may have.
        if (archiveHeld) toast.error(`${GONE} It may have been archived by your earlier archive, which was not confirmed.`);
        else toast.error(attempt.method === "delete" ? GONE : refusalText(err, attempt.fallback));
        load({ quiet: true });
        return;
      }
      refused(moduleKey, record, err, attempt.fallback);
      return;
    }
    answered(record.id, attempt);
    toast.success(attempt.done);
    setPending(null);
    settle(record.id);
    load();
  });

  const recordUrl = (moduleKey, record) => `/feature-modules/${moduleKey}/records/${record.id}`;

  const resolveCase = (record, reason) => write("injury-tracking", record, attemptFor(record, "patch",
    recordUrl("injury-tracking", record), { data: { status: "resolved" }, reason, seen_updated_at: record.updated_at },
    "Case resolved. The earlier version is kept in its history.", "Could not update the case"));

  const updateStatus = (moduleKey, record, status) => write(moduleKey, record, attemptFor(record, "patch",
    recordUrl(moduleKey, record), { data: { status } }, "Health log updated", "Could not update health log"));

  const archiveRecord = (moduleKey, record, reason) => write(moduleKey, record, attemptFor(record, "delete",
    recordUrl(moduleKey, record), reason ? { reason } : undefined, "Archived", "Could not archive health log"));

  const conflictFor = (record) => (record.id in conflicts
    ? { fields: conflicts[record.id], onDismiss: () => settle(record.id) } : undefined);

  const heldFor = (moduleKey, record) => (held[record.id]
    ? { onCheck: () => write(moduleKey, record, heldRef.current[record.id]) } : undefined);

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
                  conflict={conflictFor(record)}
                  held={heldFor("farrier-history", record)}
                  busy={busyIds.has(record.id)}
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
                  conflict={conflictFor(record)}
                  held={heldFor("medication-logs", record)}
                  busy={busyIds.has(record.id)}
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
                  conflict={conflictFor(record)}
                  held={heldFor("injury-tracking", record)}
                  busy={busyIds.has(record.id)}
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
const LogCard = ({ title, subtitle, meta, status, tone, urgent, notes, onPrimary, primaryLabel, onArchive, extra, conflict, held, busy }) => (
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
    {conflict && <ChangedSinceOpened {...conflict} />}
    {held && <NotConfirmed {...held} busy={busy} />}
    <div className="hairline mt-3 pt-3 flex items-center gap-2">
      {onPrimary && <button type="button" onClick={onPrimary} disabled={busy} className="btn-primary text-[12px] py-2 px-4 disabled:opacity-50">{primaryLabel}</button>}
      <button type="button" onClick={onArchive} disabled={busy} className="ml-auto text-[12px] text-equine-clay hover:text-equine-ink disabled:opacity-50">Archive</button>
    </div>
  </div>
);

// FF-10-R010: the answer to a write was lost on its way back. Check again sends the same write under the same request
// id: the server answers it as the first if it was saved, and saves it if it was not.
const NotConfirmed = ({ onCheck, busy }) => (
  <div role="status" className="mt-3 flex items-start gap-2 rounded-lg border border-equine-hairline bg-white p-3 text-[12.5px] text-equine-ink">
    <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-equine-clay" aria-hidden="true" />
    <div className="min-w-0 flex-1">
      Not confirmed. The connection dropped before the answer came back, so this change may already be saved. Check again
      sends the same change; it is never saved twice.
    </div>
    <button type="button" onClick={onCheck} disabled={busy} className="underline min-h-11 sm:min-h-0 disabled:opacity-50">Check again</button>
  </div>
);

// FF-10-R010: stays on the row until the person acts on the entry again or dismisses it.
const ChangedSinceOpened = ({ fields, onDismiss }) => (
  <div role="alert" className="mt-3 flex items-start gap-2 rounded-lg border border-equine-hairline bg-white p-3 text-[12.5px] text-equine-ink">
    <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-equine-clay" aria-hidden="true" />
    <div className="min-w-0 flex-1">
      This entry was changed after you opened it, so your change was not saved.
      {fields.length > 0 && <> Changed: {fields.join(", ")}.</>} Check it and try again.
    </div>
    <button type="button" onClick={onDismiss} className="underline min-h-11 sm:min-h-0">Dismiss</button>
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
