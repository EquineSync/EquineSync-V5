// FF-29-R002: the reader's own quiet hours for notification email, or the
// barn's. Dormant: the card renders nothing while the server answers 404
// (COMMS_FEATURES without recipient_quiet_hours).
import React, { useEffect, useRef, useState } from "react";
import { MoonStar } from "lucide-react";
import { api } from "../lib/api";
import { Card } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";
const ZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles", "America/Anchorage", "Pacific/Honolulu", "America/Toronto", "America/Vancouver", "Europe/London", "Europe/Dublin", "Australia/Sydney", "UTC"];
const ADJUSTED = { moved_forward_spring: "moved forward: clocks spring forward that night", first_of_repeated_fall: "first of the repeated hour: clocks fall back that night" };
const guessZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; } };

function toForm(choice) {
  return { source: choice?.source === "own" ? "own" : "barn", enabled: !!choice?.enabled,
    start: choice?.start || "21:00", end: choice?.end || "06:30", timezone: choice?.timezone || guessZone() };
}

export default function MyQuietHoursCard({ className = "" }) {
  const [view, setView] = useState(null);
  const [form, setForm] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    api.get("/notifications/quiet-hours").then(r => { if (live.current) { setView(r.data); setForm(toForm(r.data?.choice)); } })
      .catch(err => {
        if (!live.current) return;
        // Not offered (switched off) hides the card; any other failure says so.
        if (err?.response?.status === 404) setView(false);
        else setView({ loadError: "Your quiet hours could not be loaded. Try again later." });
      });
    return () => { live.current = false; };
  }, []);
  if (view?.loadError) return <Card className={`mt-6 ${className}`} data-testid="my-quiet-hours-card"><p role="alert">{view.loadError}</p></Card>;
  if (!view || !form) return null;
  const set = patch => setForm(old => ({ ...old, ...patch }));
  const save = async e => {
    e.preventDefault();
    if (busy) return;
    setBusy(true); setError(null);
    const body = form.source === "barn" ? { source: "barn" } : { source: "own", enabled: form.enabled, timezone: form.timezone,
      ...(form.enabled ? { start: form.start, end: form.end } : {}) };
    try {
      const r = await api.put("/notifications/quiet-hours", body);
      if (live.current) { setView(r.data); setForm(toForm(r.data?.choice)); }
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (live.current) setError(typeof detail === "string" ? detail : "Your quiet hours were not saved.");
    } finally { if (live.current) setBusy(false); }
  };
  const zones = ZONES.includes(form.timezone) ? ZONES : [form.timezone, ...ZONES];
  const preview = view.preview || {};
  return (
    <Card className={`mt-6 ${className}`} data-testid="my-quiet-hours-card">
      <div className="label-eyebrow">Your notifications</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><MoonStar className="w-5 h-5 text-equine-lilac" /> Your quiet hours</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">During your quiet hours, notification emails to you wait until they end. Your in-app inbox and critical notices are never held.</p>
      <form onSubmit={save} className="mt-4 space-y-3">
        <fieldset disabled={busy} className="space-y-3">
          <legend className="sr-only">Whose quiet hours apply to you</legend>
          <label className="flex items-center gap-2 text-[13.5px] text-equine-ivory"><input type="radio" name="quiet-source" checked={form.source === "barn"} onChange={() => set({ source: "barn" })} /> Follow the barn's quiet hours</label>
          <label className="flex items-center gap-2 text-[13.5px] text-equine-ivory"><input type="radio" name="quiet-source" checked={form.source === "own"} onChange={() => set({ source: "own" })} /> Use my own</label>
          {form.source === "own" && (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              <label className="block md:col-span-3"><div className="label-eyebrow mb-1.5">My time zone</div>
                <select value={form.timezone} onChange={e => set({ timezone: e.target.value })} className={input}>{zones.map(z => <option key={z} value={z}>{z}</option>)}</select></label>
              <label className="flex items-center gap-2 text-[13.5px] text-equine-ivory md:col-span-3"><input type="checkbox" checked={form.enabled} onChange={e => set({ enabled: e.target.checked })} /> Hold notification emails during my quiet hours</label>
              {form.enabled && (<>
                <label className="block"><div className="label-eyebrow mb-1.5">Quiet from</div><input type="time" value={form.start} onChange={e => set({ start: e.target.value })} className={input} /></label>
                <label className="block"><div className="label-eyebrow mb-1.5">Until</div><input type="time" value={form.end} onChange={e => set({ end: e.target.value })} className={input} /></label>
              </>)}
            </div>
          )}
        </fieldset>
        {error && <p role="alert" className="text-[13px]">{error}</p>}
        <div className="flex justify-end"><button type="submit" disabled={busy} className="btn-primary disabled:opacity-50">{busy ? "Saving…" : "Save my quiet hours"}</button></div>
      </form>
      <section className="mt-5" aria-label="Your coming quiet hours">
        <div className="label-eyebrow mb-1.5">Coming quiet hours ({preview.source === "own" ? "yours" : "the barn's"}, {preview.timezone})</div>
        {preview.windows?.length ? (
          <ul className="text-[13px] text-equine-silver/90 space-y-1" data-testid="my-quiet-hours-preview">
            {preview.windows.slice(0, 7).map(w => (
              <li key={w.starts_at}>{w.starts_local} to {w.ends_local}{w.adjusted?.length ? ` (${w.adjusted.map(a => ADJUSTED[a] || a).join("; ")})` : ""}</li>
            ))}
          </ul>
        ) : <p className="text-[13px] text-equine-silver/70">No quiet hours apply to you, so notification emails go as they happen.</p>}
        {preview.skipped_nights?.length > 0 && <p className="text-[13px] text-equine-silver/90 mt-2" data-testid="my-quiet-hours-skipped">No quiet hours on {preview.skipped_nights.join(", ")}: the clocks spring forward past your whole window.</p>}
        {preview.rule && <p className="text-[12px] text-equine-platinum/60 mt-2">{preview.rule}</p>}
      </section>
    </Card>
  );
}
