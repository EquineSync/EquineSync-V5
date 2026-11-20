import React, { useEffect, useState } from "react";
import { api } from "../lib/api";

const publicName = /^[\p{L}][\p{L}\p{M}'’-]*(?: [\p{L}][\p{M}]*\.)?$/u;
const hasCount = count => Number.isSafeInteger(count) && count >= 0;

function readRoster(data, opening, date) {
  if (!data || data.opening_id !== opening.id || data.date !== date || typeof data.show_names !== "boolean"
      || !hasCount(data.booked_count) || !hasCount(data.waitlist_count)) throw new Error("Unavailable");
  const namesShown = opening.show_names === true && data.show_names;
  const readList = (names, count) => {
    if (!namesShown) return [];
    if (!Array.isArray(names) || names.length !== count || !names.every(name => typeof name === "string" && publicName.test(name))) {
      throw new Error("Unavailable");
    }
    return names;
  };
  return { namesShown, bookedCount: data.booked_count, waitingCount: data.waitlist_count,
    booked: readList(data.booked, data.booked_count), waiting: readList(data.waitlist, data.waitlist_count) };
}

export default function GroupLessonRoster({ opening, requestConfig, capture }) {
  const [open, setOpen] = useState(false);
  const [date, setDate] = useState("");
  const [reload, setReload] = useState(0);
  const [result, setResult] = useState(null);
  const weekday = new Date(`${date}T12:00:00Z`).getUTCDay();
  const valid = Boolean(date && date >= opening.valid_from && (!opening.valid_to || date <= opening.valid_to)
    && weekday === (opening.weekday + 1) % 7);
  const key = JSON.stringify([opening.id, opening.version, opening.show_names, date, reload]);
  useEffect(() => {
    if (!open || !valid) return;
    const current = capture();
    let active = true;
    async function load() {
      try {
        const reply = await api.get(`/lesson-openings/${encodeURIComponent(opening.id)}/roster`,
          { ...requestConfig, params: { date } });
        if (active && current()) setResult({ key, roster: readRoster(reply.data, opening, date) });
      } catch {
        if (active && current()) setResult({ key, failed: true });
      }
    }
    load();
    return () => { active = false; };
  }, [open, valid, key, capture, requestConfig, opening, date]);

  if (!open) return <button className="btn-secondary mt-3" type="button" onClick={() => setOpen(true)}>View roster</button>;
  const shown = valid && result?.key === key ? result : null;
  const roster = shown?.roster;
  return <section className="mt-3 border-t border-equine-hairline pt-3" aria-label="Group roster">
    <div className="flex flex-wrap items-end gap-3">
      <label className="text-sm">Roster date
        <input className="block mt-1" type="date" min={opening.valid_from} max={opening.valid_to || undefined}
          value={date} onChange={event => { setResult(null); setDate(event.target.value); }} />
      </label>
      {valid && <button className="btn-secondary" type="button" onClick={() => setReload(n => n + 1)}>Refresh roster</button>}
      <button className="underline" type="button" onClick={() => { setResult(null); setOpen(false); }}>Close roster</button>
    </div>
    {date && !valid && <p role="alert">Choose a date when this opening runs.</p>}
    {valid && !shown && <p role="status">Loading roster…</p>}
    {shown?.failed && <p role="alert">The roster could not be loaded. Refresh to try again.</p>}
    {roster && <>
      {!roster.namesShown && <p className="mt-2 text-sm">Participant names are hidden.</p>}
      <div className="mt-2 grid gap-3 sm:grid-cols-2">
        <section><h4 className="font-medium">Booked</h4>
          <p>{roster.bookedCount} booked</p>
          {roster.namesShown && roster.booked.length > 0 && <ul aria-label="Booked riders">{roster.booked.map((name, index) => <li key={index}>{name}</li>)}</ul>}
        </section>
        <section><h4 className="font-medium">Waitlist</h4>
          <p>{roster.waitingCount} waiting</p>
          {roster.namesShown && roster.waiting.length > 0 && <ol aria-label="Waitlist order" className="list-decimal pl-5">{roster.waiting.map((name, index) => <li key={index}>{name}</li>)}</ol>}
        </section>
      </div>
    </>}
  </section>;
}
