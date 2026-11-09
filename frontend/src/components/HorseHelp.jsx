import React, { useEffect, useState } from "react";
import { api } from "../lib/api";

// Founder, 8 Nov 2026 (item 9): Help on a horse's profile lists who to turn to for this horse: its trainer, vet,
// farrier and other recurring care providers, the owner at the top for anyone who is not the owner. The server decides
// who reads it and what it holds (core/care_horse_help.py: names, company and what they are to the horse; no phone or
// email). While CARE_HORSE_HELP_ENABLED is off the route is not there, so nothing shows.
const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

export default function HorseHelp({ horseId, className = "" }) {
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    let live = true;
    setData(null);
    setOpen(false);
    if (!horseId) return undefined;
    api.get(`/horses/${encodeURIComponent(horseId)}/help`)
      .then(({ data: body }) => { if (live && Array.isArray(body?.items)) setData(body); })
      .catch(() => {});   // not offered here (404), or not read: no Help is shown
    return () => { live = false; };
  }, [horseId]);
  if (!data) return null;
  const items = data.items.filter((i) => text(i?.name));
  const empty = items.length === 0 && !text(data.owner_note);
  const listId = `horse-help-list-${horseId}`;
  return (
    <div className={className} data-testid="horse-help">
      <button type="button" className="btn-secondary" aria-expanded={open} aria-controls={open ? listId : undefined}
              onClick={() => setOpen((v) => !v)} data-testid="horse-help-button">Help</button>
      {open && (
        <section id={listId} className="rounded-xl border border-equine-hairline bg-equine-card p-4 mt-2 space-y-2"
                 aria-label="Who to turn to for this horse" data-testid="horse-help-list">
          <h2 className="font-display text-xl">Who to turn to for {text(data.horse_name) || "this horse"}</h2>
          {text(data.owner_note) && <p className="text-sm" data-testid="horse-help-owner-note">{text(data.owner_note)}</p>}
          {empty
            ? <p className="text-sm text-equine-inkMuted" role="status">No care providers are recorded for this horse yet.</p>
            : <ul className="text-sm divide-y divide-equine-hairline">
                {items.map((i, n) => (
                  <li key={`${i.kind}-${n}`} className="py-2 flex flex-wrap gap-x-3" data-testid={`horse-help-${i.kind}`}>
                    <span className="font-medium">{text(i.name)}</span>
                    <span className="text-equine-inkMuted">{text(i.label) || "Care provider"}{text(i.company) ? ` · ${text(i.company)}` : ""}</span>
                  </li>
                ))}
              </ul>}
        </section>
      )}
    </div>
  );
}
