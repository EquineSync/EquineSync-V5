import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, fmtDate, fmtDateTime } from "../lib/api";

// FF-11-R006 (CARE_WELLNESS_PULSE_ENABLED): what was recorded about the horse over the barn's
// recent days, from records the reader can already open. Counts and dates only: never a score,
// a diagnosis or "all is well" from missing records. Absent when the server does not offer it
// (switch off, or not this reader's horse: 404).
const DAY_CHOICES = [7, 14, 30];

const STATUS_LABELS = { ok: "OK", needs_attention: "needs attention", missed: "missed", not_applicable: "not applicable",
  recorded: "recorded", done: "done", partial: "partially completed", skipped: "skipped", refused: "refused",
  issue: "noted as an issue" };

// The status staff recorded on each check, or each completion's outcome, as recorded: never summed into a verdict.
function statusText(byStatus) {
  const parts = Object.entries(byStatus || {}).map(([k, n]) => `${n} ${STATUS_LABELS[k] || k}`);
  return parts.length ? ` (${parts.join(", ")})` : "";
}

function isPulse(data, horseId) {
  return Boolean(data && data.horse_id === horseId && Array.isArray(data.sources) && data.window
    && typeof data.refreshed_at === "string");
}

function Source({ source }) {
  return (
    <section className="rounded-lg border border-equine-hairline p-4 space-y-2" data-testid={`wellness-pulse-source-${source.key}`}>
      <h3 className="font-medium text-equine-ink">{source.label}</h3>
      <p className="text-sm" data-testid={`wellness-pulse-message-${source.key}`}>
        {source.message}{source.state === "stale" && source.last_recorded_day ? ` Last recorded ${fmtDate(source.last_recorded_day)}.` : ""}
      </p>
      {source.state === "recorded" && <>
        <ul className="text-sm space-y-1">
          {source.observations.map((o) => (
            <li key={o.kind}>{o.label}: {o.count} recorded{statusText(o.by_status)}{o.last_day ? `, last ${fmtDate(o.last_day)}` : ""}</li>
          ))}
        </ul>
        <p className="text-xs text-equine-inkMuted">Dates with records: {source.dates.map((d) => fmtDate(d)).join(", ")}</p>
      </>}
    </section>
  );
}

export default function OwnerWellnessPulse({ horseId }) {
  const [days, setDays] = useState(7);
  const [pulse, setPulse] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const epoch = useRef(0);

  const load = useCallback(async (span) => {
    const attempt = ++epoch.current;
    setLoading(true);
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/wellness-pulse`, { params: { days: span } });
      if (attempt !== epoch.current) return;
      if (!isPulse(data, horseId)) { setHidden(true); return; }
      setPulse(data);
      setRefreshFailed(false);
    } catch (err) {
      if (attempt !== epoch.current) return;
      if (err?.response?.status === 404) { setHidden(true); return; }
      setRefreshFailed(true);  // keep what was last loaded, labelled with when it was loaded
    } finally {
      if (attempt === epoch.current) setLoading(false);
    }
  }, [horseId]);

  useEffect(() => {  // a new horse starts empty
    setPulse(null); setHidden(false); setRefreshFailed(false);
  }, [horseId]);
  useEffect(() => {  // a new window keeps the panel, and what was shown, until it arrives
    if (horseId) load(days);
    return () => { epoch.current += 1; };
  }, [horseId, days, load]);

  if (hidden || !horseId) return null;
  if (!pulse && !refreshFailed) return null;  // the first read is still on its way
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-3" data-testid="owner-wellness-pulse">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h2 className="font-display text-2xl">Recorded observations</h2>
          {pulse && <p className="text-sm text-equine-inkMuted" data-testid="wellness-pulse-window">
            {fmtDate(pulse.window.first_day)} to {fmtDate(pulse.window.last_day)} ({pulse.window.days} barn days,{" "}
            {pulse.window.timezone}). Updated {fmtDateTime(pulse.refreshed_at)}.
          </p>}
        </div>
        <label className="text-sm flex items-center gap-2">
          Days
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} className="min-h-11" data-testid="wellness-pulse-days">
            {DAY_CHOICES.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
        </label>
      </div>
      {refreshFailed && <p className="text-sm" data-testid="wellness-pulse-refresh-failed">
        {pulse ? `This could not be refreshed. Showing what was loaded ${fmtDateTime(pulse.refreshed_at)}.`
               : "Recorded observations could not be loaded."}
      </p>}
      {pulse?.load === "partial" && <p className="text-sm" data-testid="wellness-pulse-partial">
        Part of this could not be loaded, so it is incomplete.
      </p>}
      {pulse && pulse.message && <p className="text-sm" data-testid="wellness-pulse-overall">{pulse.message}</p>}
      {pulse && <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {pulse.sources.map((s) => <Source key={s.key} source={s} />)}
      </div>}
      {pulse && <p className="text-xs text-equine-inkMuted" data-testid="wellness-pulse-note">{pulse.note}</p>}
      <button type="button" className="btn-secondary" onClick={() => load(days)} disabled={loading}>
        {loading ? "Refreshing…" : "Refresh observations"}
      </button>
    </section>
  );
}
