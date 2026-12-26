import React, { useCallback, useEffect, useRef, useState } from "react";
import { fmtDateTime } from "../lib/api";
import useCareRead from "../hooks/useCareRead";

// Owner notices PR 1 (FF-41-R003, #1700 7904421907 and 8019504214): the horse's incidents, as its owner side reads
// them. The server sends each through its allowed fields (backend/core/incident_reading.py), so this shows only what
// it is given: never an escalation note, evidence, a contact or a person's name. An incident notice links here
// (#incidents), so the section is on the page while it reads. A list the server does not offer (403/404) is left out.
const KINDS = { injury: "Injury", loose_horse: "Loose horse", medication_error: "Medication error", kick: "Kick",
  fall: "Fall", trailer: "Trailer", fence: "Fence", facility: "Facility", other: "Other" };
const LEVELS = { mild: "Mild", moderate: "Moderate", severe: "Severe" };
const STATUS = { open: "Open", escalated: "Escalated", resolved: "Resolved" };
const CONTAINMENT = { loose: "Still loose", contained: "Contained", unknown: "Not known if contained" };
const EMPTY = { rows: null, hidden: false, failed: false, retrying: false };
const label = (map, value) => map[value] || String(value || "").replace(/_/g, " ") || "Not recorded";
const text = (value) => (typeof value === "string" && value.trim() ? value : null);
// An ISO date-time only: Date.parse alone turns words into a date.
const ISO = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/;
const when = (value) => (typeof value === "string" && ISO.test(value) && Number.isFinite(Date.parse(value))
  ? fmtDateTime(value) : null);

function Incident({ row }) {
  const loose = row.loose_horse || null;
  const med = row.medication_error || null;
  const happened = when(row.occurred_at);
  const resolvedAt = when(row.resolved_at);
  const given = med && [med.medication_name, text(med.dose_given) && `given ${med.dose_given}`,
    text(med.dose_expected) && `expected ${med.dose_expected}`, text(med.route)].filter(Boolean).join(" · ");
  return (
    <li className="py-3 space-y-1" data-testid={`owner-incident-${row.id}`}>
      <p className="font-medium text-equine-ivory break-words">{text(row.title) || label(KINDS, row.type)}</p>
      <p className="text-equine-inkMuted">
        {label(KINDS, row.type)} · {label(LEVELS, row.severity)} ·{" "}
        {happened ? <time dateTime={row.occurred_at}>{happened}</time> : <span>Time not recorded</span>}
      </p>
      <p>Status: {label(STATUS, row.status)}</p>
      {text(row.description) && <p className="break-words">{row.description}</p>}
      {loose && text(loose.last_seen_location) && <p>
        Last seen: {loose.last_seen_location}{loose.containment ? ` · ${label(CONTAINMENT, loose.containment)}` : ""}
      </p>}
      {med && text(med.medication_name) && <p className="break-words">Medication: {given}</p>}
      {text(row.follow_up) && <p className="break-words">Follow-up: {row.follow_up}</p>}
      {row.status === "resolved" && text(row.resolution) && <p className="break-words">
        Resolved{resolvedAt ? ` ${resolvedAt}` : ""}: {row.resolution}
      </p>}
    </li>
  );
}

export default function OwnerIncidentsPanel({ horseId }) {
  const [state, setState] = useState(EMPTY);
  const epoch = useRef(0);
  const read = useCareRead(() => { epoch.current += 1; setState(EMPTY); }, horseId);
  const load = useCallback(async () => {
    const attempt = ++epoch.current;
    setState((s) => ({ ...s, retrying: s.failed }));  // a retry keeps the section (and focus) in place
    try {
      const { data } = await read("/incidents", { params: { horse_id: horseId } });
      if (attempt !== epoch.current) return;
      if (!Array.isArray(data)) throw new Error("not a list");
      // An older server ignores ?horse_id= and sends every horse's incidents (#1700 8031586656): keep this horse's.
      const rows = data.filter((row) => row?.horse_id === horseId);
      setState({ rows, hidden: false, failed: false, retrying: false });
    } catch (err) {
      if (attempt !== epoch.current) return;
      const status = err?.response?.status;
      const hidden = status === 403 || status === 404;
      setState({ rows: null, hidden, failed: !hidden, retrying: false });
    }
  }, [read, horseId]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load]);
  if (!horseId || state.hidden) return null;
  const { rows, failed, retrying } = state;
  return (
    <section id="incidents" aria-labelledby="owner-incidents-title" data-testid="owner-incidents"
      className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2">
      <h2 id="owner-incidents-title" className="font-display text-2xl">Incidents</h2>
      {!rows && !failed && <p className="text-sm text-equine-inkMuted" role="status">Loading incidents…</p>}
      {failed && <div className="space-y-2">
        <p className="text-sm" role="status">Incidents could not be loaded. They are not shown, not missing.</p>
        <button type="button" className="btn-secondary" onClick={load} disabled={retrying}>
          {retrying ? "Loading…" : "Try loading incidents again"}</button>
      </div>}
      {rows && rows.length === 0 && (
        <p className="text-sm text-equine-inkMuted" role="status">No incidents are recorded for this horse.</p>)}
      {rows && rows.length > 0 && <ul className="text-sm divide-y divide-equine-hairline">
        {rows.map((row) => <Incident key={row.id} row={row} />)}
      </ul>}
    </section>
  );
}
