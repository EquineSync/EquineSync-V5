// G1 WS-E (ES-FEAT-TASKS-011 quiet hours, -014 time zone): the barn's clock.
// Email and SMS notices are held during quiet hours and sent when they end;
// the inbox and critical tasks are never held. The time zone decides where
// the barn's day starts for Today and for recurring tasks.
import React, { useEffect, useState } from "react";
import { MoonStar } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";
const ZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles", "America/Anchorage", "Pacific/Honolulu", "America/Toronto", "America/Vancouver", "Europe/London", "Europe/Dublin", "Australia/Sydney", "UTC"];

export default function QuietHoursCard({ className = "" }) {
  const [barn, setBarn] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.get("/barn").then((r) => setBarn(r.data || {})).catch(() => setBarn(null)); }, []);
  if (!barn) return null;
  const set = (patch) => setBarn({ ...barn, ...patch });
  const save = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      const { id, updated_at, _id, ...body } = barn;
      const r = await api.put("/barn", body);
      setBarn(r.data || barn); toast.success("Barn clock saved");
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not save"); }
    finally { setBusy(false); }
  };
  const tzOptions = ZONES.includes(barn.timezone) || !barn.timezone ? ZONES : [barn.timezone, ...ZONES];
  return (
    <Card className={className} data-testid="quiet-hours-card">
      <div className="label-eyebrow">Barn clock</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><MoonStar className="w-5 h-5 text-equine-lilac" /> Time zone and quiet hours</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">The time zone decides where the barn's day starts for Today and for recurring tasks. During quiet hours, email and text notices wait until morning; the in-app inbox and critical tasks are never held.</p>
      <form onSubmit={save} className="grid grid-cols-1 md:grid-cols-4 gap-3 mt-4">
        <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Time zone</div>
          <select value={barn.timezone || "America/New_York"} onChange={(e) => set({ timezone: e.target.value })} data-testid="barn-timezone" className={input}>{tzOptions.map((z) => <option key={z} value={z}>{z}</option>)}</select></label>
        <label className="flex items-end gap-2 text-[13.5px] text-equine-ivory pb-3 md:col-span-2"><input type="checkbox" checked={!!barn.quiet_hours_enabled} onChange={(e) => set({ quiet_hours_enabled: e.target.checked })} data-testid="quiet-hours-enabled" /> Hold email and text notices during quiet hours</label>
        {barn.quiet_hours_enabled && (<>
          <label className="block"><div className="label-eyebrow mb-1.5">Quiet from</div><input type="time" value={barn.quiet_hours_start || "21:00"} onChange={(e) => set({ quiet_hours_start: e.target.value })} data-testid="quiet-hours-start" className={input} /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Until</div><input type="time" value={barn.quiet_hours_end || "06:30"} onChange={(e) => set({ quiet_hours_end: e.target.value })} data-testid="quiet-hours-end" className={input} /></label>
        </>)}
        <div className="md:col-span-4 flex justify-end"><button type="submit" disabled={busy} data-testid="quiet-hours-save" className="btn-primary disabled:opacity-50">{busy ? "Saving…" : "Save barn clock"}</button></div>
      </form>
    </Card>
  );
}
