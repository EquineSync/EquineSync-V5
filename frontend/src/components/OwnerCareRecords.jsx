import React, { useCallback, useEffect, useRef, useState } from "react";
import { fmtDateTime } from "../lib/api";
import useCareRead from "../hooks/useCareRead";

// Founder, 31 Oct 2026 15:21Z: owners see every care item on their horse. The barn's daily checks and alerts,
// as recorded: what was checked, the status staff recorded, when. Notes are not shown here until the reviewed
// notes release, whatever the server returns. A list the server does not offer (403/404) is left out.
const CHECK_LABELS = { feed: "Feed check", hay: "Hay check", hay_net: "Hay net check", water: "Water check",
  bedding: "Bedding check", general: "General observation" };
const CHECK_STATUS = { ok: "OK", needs_attention: "Needs attention", missed: "Missed", not_applicable: "Not applicable" };
const ALERT_STATUS = { open: "Open", acknowledged: "Acknowledged by the barn", closed: "Closed" };
const SEVERITY = { info: "Information", attention: "Needs attention", urgent: "Urgent" };  // routes/horse_ledger._SEVERITY_RANK
const label = (map, value) => map[value] || String(value || "").replace(/_/g, " ") || "Recorded";

function useList(read, horseId, path) {
  const [state, setState] = useState({ rows: null, hidden: false, failed: false });
  const epoch = useRef(0);
  const load = useCallback(async () => {
    const attempt = ++epoch.current;
    setState((s) => ({ ...s, failed: false }));
    try {
      const { data } = await read(`/horse-ledger/${encodeURIComponent(horseId)}/${path}`, { params: { limit: 20 } });
      if (attempt !== epoch.current) return;
      if (!Array.isArray(data?.items)) throw new Error("not a list");
      setState({ rows: data.items, hidden: false, failed: false });
    } catch (err) {
      if (attempt !== epoch.current) return;
      const status = err?.response?.status;
      setState({ rows: null, hidden: status === 403 || status === 404, failed: !(status === 403 || status === 404) });
    }
  }, [read, horseId, path]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load]);
  return [state, load];
}

function Section({ title, testid, state, reload, empty, children }) {
  if (state.hidden) return null;
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2" data-testid={testid}>
      <h2 className="font-display text-2xl">{title}</h2>
      {state.failed && <div className="space-y-2">
        <p className="text-sm">{title} could not be loaded. They are not shown, not missing.</p>
        <button type="button" className="btn-secondary" onClick={reload}>Try again</button>
      </div>}
      {state.rows && state.rows.length === 0 && <p className="text-sm text-equine-inkMuted">{empty}</p>}
      {state.rows && state.rows.length > 0 && <ul className="text-sm divide-y divide-equine-hairline">{children}</ul>}
    </section>
  );
}

export default function OwnerCareRecords({ horseId }) {
  const read = useCareRead(() => {}, horseId);
  const [checks, reloadChecks] = useList(read, horseId, "daily-checks");
  const [alerts, reloadAlerts] = useList(read, horseId, "alerts");
  if (!horseId) return null;
  return (
    <>
      <Section title="Daily checks" testid="owner-daily-checks" state={checks} reload={reloadChecks}
        empty="No daily checks are recorded for this horse yet.">
        {(checks.rows || []).map((c) => (
          <li key={c.id} className="py-2 flex flex-wrap gap-x-3" data-testid={`owner-daily-check-${c.id}`}>
            <span className="font-medium">{label(CHECK_LABELS, c.check_type)}</span>
            <span>{label(CHECK_STATUS, c.status)}</span>
            <time dateTime={c.checked_at} className="text-equine-inkMuted">{fmtDateTime(c.checked_at)}</time>
          </li>
        ))}
      </Section>
      <Section title="Alerts" testid="owner-alerts" state={alerts} reload={reloadAlerts}
        empty="No alerts are recorded for this horse.">
        {(alerts.rows || []).map((a) => (
          <li key={a.id} className="py-2 flex flex-wrap gap-x-3" data-testid={`owner-alert-${a.id}`}>
            <span className="font-medium">{label({}, a.alert_type)}</span>
            <span>{label(SEVERITY, a.severity)}</span>
            <span>{label(ALERT_STATUS, a.status)}</span>
            <span className="text-equine-inkMuted">
              Opened {fmtDateTime(a.first_seen_at)}{a.closed_at ? `, closed ${fmtDateTime(a.closed_at)}` : ""}
            </span>
          </li>
        ))}
      </Section>
    </>
  );
}
