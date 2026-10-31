import React, { useCallback, useEffect, useRef, useState } from "react";
import { fmtDateTime } from "../lib/api";
import useCareRead from "../hooks/useCareRead";

// Founder, 31 Oct 2026 15:21Z: owners see every care item on their horse. The barn's daily checks and alerts,
// as recorded: what was checked, the status staff recorded, when. Notes are not shown here until the reviewed
// notes release, whatever the server returns. A list the server does not offer (403/404) is left out.
const CHECK_LABELS = { feed: "Feed check", hay: "Hay check", hay_net: "Hay net check", water: "Water check",
  bedding: "Bedding check", general: "General observation" };
// An alert is raised from a check, so its type is the check's type (routes/horse_ledger._upsert_alert_from_check).
const ALERT_LABELS = { feed: "Feed", hay: "Hay", hay_net: "Hay net", water: "Water", bedding: "Bedding",
  general: "General" };
const CHECK_STATUS = { ok: "OK", needs_attention: "Needs attention", missed: "Missed", not_applicable: "Not applicable" };
const ALERT_STATUS = { open: "Open", acknowledged: "Acknowledged by the barn", closed: "Closed" };
const SEVERITY = { info: "Information", attention: "Needs attention", urgent: "Urgent" };  // routes/horse_ledger._SEVERITY_RANK
const label = (map, value) => map[value] || String(value || "").replace(/_/g, " ") || "Recorded";
const EMPTY = { rows: null, hidden: false, failed: false, retrying: false };
// An ISO date-time only: Date.parse alone turns words like "colic 12" into a date.
const ISO = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/;

// A time only when it is one: a value that does not parse is never shown as text.
function When({ value }) {
  if (typeof value !== "string" || !ISO.test(value) || !Number.isFinite(Date.parse(value))) return <span>Time not recorded</span>;
  return <time dateTime={value}>{fmtDateTime(value)}</time>;
}

function useList(read, horseId, path, params) {
  const [state, setState] = useState(EMPTY);
  const epoch = useRef(0);
  const key = JSON.stringify(params);
  const load = useCallback(async () => {
    const attempt = ++epoch.current;
    setState((s) => ({ ...s, retrying: s.failed }));  // a retry keeps the section (and focus) in place
    try {
      const { data } = await read(`/horse-ledger/${encodeURIComponent(horseId)}/${path}`, { params: JSON.parse(key) });
      if (attempt !== epoch.current) return;
      if (!Array.isArray(data?.items)) throw new Error("not a list");
      setState({ rows: data.items, hidden: false, failed: false, retrying: false });
    } catch (err) {
      if (attempt !== epoch.current) return;
      const status = err?.response?.status;
      setState({ rows: null, hidden: status === 403 || status === 404, failed: !(status === 403 || status === 404),
                 retrying: false });
    }
  }, [read, horseId, path, key]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load]);
  const clear = useCallback(() => { epoch.current += 1; setState(EMPTY); }, []);
  return [state, load, clear];
}

function Section({ title, testid, state, reload, empty, children }) {
  if (state.hidden || (!state.rows && !state.failed)) return null;  // left out, or still loading
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2" data-testid={testid}>
      <h2 className="font-display text-2xl">{title}</h2>
      {state.failed && <div className="space-y-2">
        <p className="text-sm" role="status">{title} could not be loaded. They are not shown, not missing.</p>
        <button type="button" className="btn-secondary" onClick={reload} disabled={state.retrying}>
          {state.retrying ? "Loading…" : `Try loading ${title.toLowerCase()} again`}</button>
      </div>}
      {state.rows && state.rows.length === 0 && <p className="text-sm text-equine-inkMuted" role="status">{empty}</p>}
      {state.rows && state.rows.length > 0 && <ul className="text-sm divide-y divide-equine-hairline">{children}</ul>}
    </section>
  );
}

const Field = ({ name, children }) => <span><span className="sr-only">{name}: </span>{children}</span>;

function AlertRow({ a }) {
  return (
    <li className="py-2 flex flex-wrap gap-x-3" data-testid={`owner-alert-${a.id}`}>
      <span className="font-medium">{label(ALERT_LABELS, a.alert_type)}</span>
      <Field name="Severity">{label(SEVERITY, a.severity)}</Field>
      <Field name="Status">{label(ALERT_STATUS, a.status)}</Field>
      <span className="text-equine-inkMuted">Opened <When value={a.first_seen_at} />
        {a.closed_at ? <>, closed <When value={a.closed_at} /></> : null}</span>
    </li>
  );
}

export default function OwnerCareRecords({ horseId }) {
  const clears = useRef([]);
  const read = useCareRead(() => clears.current.forEach((clear) => clear()), horseId);
  const [checks, reloadChecks, clearChecks] = useList(read, horseId, "daily-checks", { limit: 20 });
  const [open, reloadOpen, clearOpen] = useList(read, horseId, "alerts", { limit: 20, status: "active" });
  const [closed, reloadClosed, clearClosed] = useList(read, horseId, "alerts", { limit: 10, status: "closed" });
  clears.current = [clearChecks, clearOpen, clearClosed];
  if (!horseId) return null;
  return (
    <>
      <Section title="Daily checks" testid="owner-daily-checks" state={checks} reload={reloadChecks}
        empty="No daily checks are recorded for this horse yet.">
        {(checks.rows || []).map((c) => (
          <li key={c.id} className="py-2 flex flex-wrap gap-x-3" data-testid={`owner-daily-check-${c.id}`}>
            <span className="font-medium">{label(CHECK_LABELS, c.check_type)}</span>
            <Field name="Status">{label(CHECK_STATUS, c.status)}</Field>
            <span className="text-equine-inkMuted"><When value={c.checked_at} /></span>
          </li>
        ))}
      </Section>
      <Section title="Open alerts" testid="owner-open-alerts" state={open} reload={reloadOpen}
        empty="No open alerts for this horse.">
        {(open.rows || []).map((a) => <AlertRow key={a.id} a={a} />)}
      </Section>
      <Section title="Closed alerts" testid="owner-closed-alerts" state={closed} reload={reloadClosed}
        empty="No closed alerts are recorded for this horse.">
        {(closed.rows || []).map((a) => <AlertRow key={a.id} a={a} />)}
      </Section>
    </>
  );
}
