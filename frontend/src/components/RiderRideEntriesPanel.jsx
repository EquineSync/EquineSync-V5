/**
 * A horse's training log: the rides its riders added from their own device (FF-48-R005 PR D, founder FF48-1,
 * 2026-11-15T12:50:01Z: "FF48-1 duration may be shared"). Each is the ride's day and length, and nothing else: no
 * reading, no device, never a lesson or a training session (founder TQ1, 2026-11-22T02:40:55Z: "Training sessions only
 * occur when trainer is the rider."). Behind AI_FEATURES=rider_health: a 404 (the switch off, or a reader who isn't this
 * horse's) shows nothing; another failure says the list could not be loaded, so no one takes a gap for "none".
 */
import React, { useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";

function length(seconds) {
  if (seconds == null) return "length not recorded";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h) return `${h} h ${m} min`;
  if (m) return s ? `${m} min ${s} s` : `${m} min`;
  return `${s} s`;
}

export default function RiderRideEntriesPanel({ horseId }) {
  const [rows, setRows] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    setRows(null);
    setFailed(false);
    api.get(`/rider-health/horses/${encodeURIComponent(horseId)}/ride-entries`)
      .then((r) => { if (alive) setRows(r.data?.entries || []); })
      .catch((e) => {
        if (!alive) return;
        const status = e?.response?.status;
        if (status === 404 || status === 403) setRows([]);   // off, or not this horse's log: nothing to show
        else setFailed(true);
      });
    return () => { alive = false; };
  }, [horseId]);

  if (failed) {
    return <p className="text-[13.5px] text-equine-clay mb-4" role="alert">Rides added by riders could not be loaded.</p>;
  }
  if (!rows || !rows.length) return null;
  return (
    <section className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mb-4" data-testid="rider-ride-entries">
      <div className="label-eyebrow mb-1">Rides added by riders</div>
      <p className="text-[12.5px] text-equine-inkMuted mb-2">
        Each rider added the day and length of their own ride. These are not lessons or training sessions.
      </p>
      <ul className="divide-y divide-equine-hairline">
        {rows.map((r) => (
          <li key={r.id} className="py-2">
            <p className="text-[14px] text-equine-ink">{fmtDate(r.ride_date)} · {length(r.duration_seconds)}</p>
            <p className="text-[12.5px] text-equine-inkMuted">{r.label}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
