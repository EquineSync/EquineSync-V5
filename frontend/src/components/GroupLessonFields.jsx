import React, { useState } from "react";

import { groupChoices } from "../lib/groupLessonNames";
export { groupName } from "../lib/groupLessonNames";

export function GroupTrainerField({ trainers, value, onChange }) {
  const [query, setQuery] = useState("");
  const choices = groupChoices(trainers, query, "Trainer");
  return <div>
    <label className="block text-sm text-equine-inkMuted">Find a trainer
      <input className="block mt-1 w-full" type="search" value={query}
        onChange={event => { setQuery(event.target.value); onChange(""); }} />
    </label>
    <label className="block mt-2 text-sm text-equine-inkMuted">Trainer
      <select className="block mt-1 w-full" value={value} onChange={event => onChange(event.target.value)}>
        <option value="">Choose a trainer</option>
        {choices.map(choice => <option key={choice.id} value={choice.id} disabled={choice.ambiguous}>{choice.label}</option>)}
      </select>
    </label>
    {choices.some(choice => choice.ambiguous) && <p className="mt-1 text-sm text-equine-inkMuted">
      Some trainers share a display name. Narrow the search by name or exact trainer reference to choose one.
    </p>}
    {query.trim() && !choices.length && <p className="mt-1 text-sm text-equine-inkMuted">No matching trainers.</p>}
  </div>;
}

export default function GroupLessonFields({ form, onChange, riders }) {
  const [query, setQuery] = useState("");
  const entries = form.eligible;
  const selected = new Map(entries.map(entry => [entry.rider_id, entry]));
  const directory = new Map(riders.filter(rider => typeof rider?.id === "string").map(rider => [rider.id, rider]));
  // A saved rider may be outside the directory page. Keep the selection (and date) on unrelated edits.
  const ids = [...new Set([...directory.keys(), ...selected.keys()])];
  const choices = groupChoices(ids.map(id => directory.get(id) || { id }), query, "Rider");
  const setEntries = eligible => onChange({ eligible });
  const toggle = id => setEntries(selected.has(id)
    ? entries.filter(entry => entry.rider_id !== id)
    : [...entries, { rider_id: id, starts_on: null }]);
  const setDate = (id, value) => setEntries(entries.map(entry =>
    entry.rider_id === id ? { ...entry, starts_on: value || null } : entry));

  return <>
    <label className="block">
      <span className="text-sm text-equine-inkMuted">Capacity</span>
      <input className="block mt-1 w-full" type="number" min={2} max={30} step={1} value={form.capacity}
        onChange={event => onChange({ capacity: event.target.value })} />
    </label>
    <label className="self-center">
      <input type="checkbox" checked={form.show_names} onChange={event => onChange({ show_names: event.target.checked })} /> Show participant names
    </label>
    <fieldset className="sm:col-span-2">
      <legend className="text-sm text-equine-inkMuted">Eligible riders</legend>
      {ids.length > 0 && <label className="block mt-2 text-sm">Find an eligible rider
        <input className="block mt-1 w-full" type="search" value={query} onChange={event => setQuery(event.target.value)} />
      </label>}
      {choices.some(choice => choice.ambiguous) && <p className="mt-1 text-sm text-equine-inkMuted">
        Some riders share a display name. Narrow the search by name or exact rider reference to edit their eligibility.
      </p>}
      {choices.length ? <ul className="mt-2 space-y-2">{choices.map(({ id, label, ambiguous }) => <li key={id} className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <label><input type="checkbox" disabled={ambiguous} checked={selected.has(id)} onChange={() => toggle(id)} /> {label}</label>
          {selected.has(id) && <label className="text-sm text-equine-inkMuted">Eligible from {label} (optional)
            <input className="ml-2" type="date" disabled={ambiguous} value={selected.get(id).starts_on || ""}
              onChange={event => setDate(id, event.target.value)} />
          </label>}
        </li>)}</ul> : <p className="mt-1 text-sm text-equine-inkMuted">{query.trim() ? "No matching riders." : "No riders are listed."}</p>}
    </fieldset>
  </>;
}
