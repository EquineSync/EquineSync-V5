import { useSearchParams } from "react-router-dom";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Plus, AlertTriangle } from "lucide-react";
import { api, fmtDate, fmtTime } from "../lib/api";
import { Card, PageHeader, StatusPill, Empty } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import IncidentDraft from "../components/IncidentDraft";
import PendingWrites from "../components/PendingWrites";
import { subscribe as subscribeWriteQueue } from "../lib/writeQueue";
import { useQueueKey } from "../hooks/useQueueKey";
import SyncConflictsCard from "../components/SyncConflictsCard";
import IncidentDetail from "../components/IncidentDetail";
import ProtectedReportCard from "../components/ProtectedReportCard";

// G1 WS-E: medication error and loose horse carry their own facts (ES-FEAT-INCIDENT-004, -005).
const INCIDENT_TYPES = ["injury", "loose_horse", "medication_error", "kick", "fall", "trailer", "fence", "facility", "other"];
const isMedError = (form) => form.type === "medication_error";
const isLoose = (form) => form.type === "loose_horse";
const SEVERITIES = ["mild", "moderate", "severe"];

function defaultOccurredAt() {
  // Local ISO without seconds → "YYYY-MM-DDTHH:mm" for the datetime-local input.
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function Incidents() {
  const [params] = useSearchParams();
  // FF-39-R003: a report saved after the connection drops is stored encrypted under the barn's key, asked for here.
  useQueueKey("incident");
  const [items, setItems] = useState([]);
  const [horses, setHorses] = useState([]);
  const [addOpen, setAddOpen] = useState(false);

  const load = useCallback(() => api.get("/incidents").then((r) => setItems(r.data)), []);
  // WS-D4: reload the list when a queued report finishes sending.
  useEffect(() => {
    let synced = 0;
    return subscribeWriteQueue((q) => {
      const n = q.filter((x) => x.kind === "incident" && x.state === "synced").length;
      if (n > synced) { synced = n; load(); }
    });
  }, [load]);
  useEffect(() => {
    load();
    api.get("/horses").then((r) => setHorses(r.data));
  }, [load]);

  const horseOptions = useMemo(
    () => [
      { v: "__none__", l: "— Facility-wide (no horse) —" },
      ...horses.map((h) => ({ v: h.id, l: h.name })),
    ],
    [horses],
  );

  const fields = useMemo(() => [
    { key: "type", label: "Type", kind: "select", opts: INCIDENT_TYPES, required: true },
    { key: "severity", label: "Severity", kind: "select", opts: SEVERITIES, required: true },
    { key: "horse_id", label: "Horse", kind: "select", opts: horseOptions, full: true },
    { key: "medication_name", label: "Medication", showWhen: isMedError, placeholder: "What was involved" },
    { key: "dose_given", label: "Dose actually given", showWhen: isMedError, placeholder: "e.g. 2 scoops" },
    { key: "dose_expected", label: "Dose that was due", showWhen: isMedError, placeholder: "e.g. 1 scoop" },
    { key: "route", label: "Route", showWhen: isMedError, placeholder: "oral, IM, topical" },
    { key: "last_seen_location", label: "Last seen", showWhen: isLoose, placeholder: "Where the horse was last seen" },
    { key: "containment", label: "Contained?", kind: "select", showWhen: isLoose, opts: [{ v: "loose", l: "Still loose" }, { v: "contained", l: "Contained" }, { v: "unknown", l: "Unknown" }] },
    { key: "title", label: "Title", required: true, full: true, placeholder: "Incident title" },
    { key: "occurred_at", label: "Occurred at", type: "datetime-local", required: true, full: true },
    { key: "description", label: "What happened", required: true, kind: "textarea", rows: 4, full: true, placeholder: "Brief, factual account. Who was there, what was observed, action taken." },
    { key: "follow_up", label: "Follow-up", kind: "textarea", rows: 2, full: true, placeholder: "Optional: vet called, monitoring plan, follow-up date." },
  ], [horseOptions]);

  const transform = ({ medication_name, dose_given, dose_expected, route, last_seen_location, containment, ...form }) => ({
    ...form,
    // datetime-local → ISO with seconds
    occurred_at: form.occurred_at ? new Date(form.occurred_at).toISOString() : new Date().toISOString(),
    horse_id: form.horse_id && form.horse_id !== "__none__" ? form.horse_id : null,
    medication_error: form.type === "medication_error" ? { medication_name, dose_given, dose_expected, route } : null,
    loose_horse: form.type === "loose_horse" ? { last_seen_location, containment: containment || "unknown" } : null,
  });
  const [openId, setOpenId] = useState(params.get("incidentId"));
  useEffect(()=>setOpenId(params.get("incidentId")),[params]);

  return (
    <div data-testid="incidents-page">
      <PendingWrites kinds={["incident"]} testid="incidents-pending-writes" />
      <SyncConflictsCard title="Incident Reports Flagged as Possible Duplicates" />
      {/* G1 WS-E (HLF-115): protected reporting, read by safeguarding leads only */}
      <ProtectedReportCard className="mb-6" />
      <PageHeader
        eyebrow="Safety"
        title="Incident Reports"
        subtitle="Calm, factual record of safety events. Document quickly while the details are fresh."
        action={
          <button
            onClick={() => setAddOpen(true)}
            data-testid="incidents-add-btn"
            className="btn-primary inline-flex items-center gap-2"
          >
            <Plus className="w-4 h-4" /> Report Incident
          </button>
        }
      />

      {items.length === 0 ? (
        <Empty>
          <AlertTriangle strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-inkMuted" />
          <div className="font-display text-2xl text-equine-ink mb-1">No incidents reported</div>
          <div className="text-sm text-equine-inkMuted mb-4">A clean record is a good thing. Report any safety event — even minor — to build a trustworthy timeline.</div>
          <button onClick={() => setAddOpen(true)} data-testid="incidents-empty-add" className="btn-primary inline-flex items-center gap-2">
            <Plus className="w-4 h-4" /> Report First Incident
          </button>
        </Empty>
      ) : (
        <Card hover={false}>
          {items.map((i) => (
            <div key={i.id} data-testid={`incident-${i.id}`} className="py-4 hairline">
              <div className="flex items-center justify-between gap-3 mb-1 flex-wrap">
                <div className="font-display text-xl text-equine-ink">{i.title}</div>
                <div className="flex items-center gap-2 flex-wrap">
                  {i.status && i.status !== "open" && <StatusPill tone={i.status === "resolved" ? "success" : "critical"} data-testid={`incident-status-${i.id}`}>{i.status === "escalated" ? `escalated · ${String(i.escalation_level || "").replace(/_/g, " ")}` : i.status}</StatusPill>}
                  {i.preserved_at && <StatusPill tone="neutral">evidence preserved</StatusPill>}
                  <StatusPill tone={i.severity === "severe" ? (i.status === "resolved" ? "critical" : "urgent") : i.severity === "moderate" ? "warning" : "neutral"}>
                    {i.severity || "moderate"}
                  </StatusPill>
                </div>
              </div>
              <div className="text-sm text-equine-inkMuted">
                {fmtDate(i.occurred_at)} · {fmtTime(i.occurred_at)}
                {i.horse_name ? ` · ${i.horse_name}` : " · Facility"}
                {i.reported_by ? ` · Reported by ${i.reported_by}` : ""}
              </div>
              <div className="text-equine-inkMuted/80 text-[15px] mt-2">{i.description}</div>
              {i.follow_up && <div className="text-sm text-equine-ink mt-2">Follow-up: {i.follow_up}</div>}
              {i.medication_error && <div className="text-sm text-equine-inkMuted mt-1">Medication error: {i.medication_error.medication_name} · given {i.medication_error.dose_given || "?"}{i.medication_error.dose_expected ? `, due ${i.medication_error.dose_expected}` : ""}{i.medication_error.route ? ` · ${i.medication_error.route}` : ""}</div>}
              {i.loose_horse && <div className="text-sm text-equine-inkMuted mt-1">Loose horse: last seen {i.loose_horse.last_seen_location} · {String(i.loose_horse.containment || "unknown").replace(/_/g, " ")}</div>}
              <button type="button" onClick={() => setOpenId(openId === i.id ? null : i.id)} data-testid={`incident-open-${i.id}`} className="btn-secondary text-sm !py-1.5 !px-3 mt-3">
                {openId === i.id ? "Close" : "Contacts, Escalation and Evidence"}
              </button>
              {openId === i.id && <IncidentDetail key={i.id} incidentId={i.id} onChanged={load} />}
            </div>
          ))}
        </Card>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Report Incident"
        eyebrow="Safety"
        fields={fields}
        endpoint="/incidents"
        queueKind="incident"
        queueMeta={{ label: "Incident report" }}
        initialValues={{ occurred_at: defaultOccurredAt(), severity: "moderate" }}
        transform={transform}
        renderTop={(form, { fill }) => <>
          {/* FF-41-R003 PR 1: the horse's owner side reads the report, its follow-up and how it was resolved. */}
          {form.horse_id && form.horse_id !== "__none__" && <p className="text-sm text-equine-ink mb-3"
            data-testid="incidents-add-owner-note">
            {`${horses.find((h) => h.id === form.horse_id)?.name || "This horse"}'s owner can read this report.`}</p>}
          <IncidentDraft horseId={form.horse_id} fill={fill} />
        </>}
        submitLabel="Save Report"
        testidPrefix="incidents-add"
        onCreated={load}
      />

      {/* Mobile FAB — fast in-the-moment safety logging */}
      <button
        type="button"
        onClick={() => setAddOpen(true)}
        className="fab lg:hidden"
        data-testid="incidents-fab"
        aria-label="Report Incident"
      >
        <Plus strokeWidth={1.8} className="w-7 h-7" />
      </button>
    </div>
  );
}
