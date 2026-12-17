import React, { useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";
import { isGroupLabel } from "../lib/groupLessonNames";

// Mounted for one effective booking. A later selection, refresh or sign-in discards the previous names.
export default function FamilyGroupParticipants({ booking }) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState(null);
  const reads = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => setResult(null));
  const load = async () => {
    const current = capture();
    const read = ++reads.current;
    setOpen(true); setResult(null);
    try {
      const { data } = await api.get(`/my-lessons/group-lessons/${encodeURIComponent(booking.opening_id)}/participants`,
        { ...requestConfig, params: { date: booking.date, rider_id: booking.rider_id } });
      if (!current() || read !== reads.current) return;
      if (data?.opening_id !== booking.opening_id || data.date !== booking.date || data.rider_id !== booking.rider_id
        || typeof data.show_names !== "boolean"
        || !Number.isSafeInteger(data.booked_count) || data.booked_count < 1
        || (data.show_names && (!Array.isArray(data.booked) || data.booked.length !== data.booked_count - 1
          || !data.booked.every(isGroupLabel)))) throw new Error("Unavailable");
      setResult({ total: data.booked_count, names: data.show_names ? data.booked : null });
    } catch {
      if (current() && read === reads.current) setResult({ failed: true });
    }
  };
  if (locked) return null;
  if (!open) return <button type="button" className="btn-secondary mt-3" onClick={load}>Show participants</button>;
  return <section className="mt-3" aria-label="Other participants">
    {result?.failed ? <p role="alert">Participant information could not be loaded.</p>
      : !result ? <p role="status">Loading participants…</p> : <>
        <p>{result.total} booked</p>
        {result.names === null ? <p>Participant names are hidden.</p> : result.names.length
          ? <ul aria-label="Other booked riders">{result.names.map((name, i) => <li key={i}>{name}</li>)}</ul>
          : <p>No other riders are booked.</p>}
      </>}
    <div className="mt-2 flex flex-wrap gap-3">
      <button type="button" className="btn-secondary" onClick={load}>Refresh participants</button>
      <button type="button" className="underline" onClick={() => { reads.current++; setResult(null); setOpen(false); }}>Close participants</button>
    </div>
  </section>;
}
