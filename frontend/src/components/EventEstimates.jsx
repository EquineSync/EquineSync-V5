import { newOperationId } from "../lib/providerVisits";
import React, { useState } from "react";
import { Card } from "./Primitives";
import { words } from "./EventSectionPage";

const kinds = ["coaching", "hauling", "stalls", "preparation", "other"];
const bases = ["per_rider", "per_horse", "shared"];
const money = cents => (cents / 100).toFixed(2);
const isCents = value => Number.isSafeInteger(value) && value >= 0;
const validAmount = line => line && kinds.includes(line.kind) && bases.includes(line.basis) && typeof line.label === "string";
export function validEstimate(data, event) {
  return data?.event_id === event.id && typeof data.label === "string" && Number.isInteger(data.version) &&
    data.parties && !Array.isArray(data.parties) && typeof data.parties === "object" &&
    Object.values(data.parties).every(party => isCents(party?.total_cents) && Array.isArray(party.lines) &&
      party.lines.every(line => validAmount(line) && isCents(line.cents) && isCents(line.inputs?.amount_cents) && typeof line.method === "string")) &&
    (!event.can_manage || (Array.isArray(data.items) && data.items.every(line => validAmount(line) && isCents(line.amount_cents))));
}

// Budgets have a separate audience. This screen keeps only the estimate projection.
export const estimateFields = ({ event_id, version, label, parties, items }, event) =>
  event.can_manage ? { event_id, version, label, parties, items } : { event_id, version, label, parties };

const blank = () => ({ key: newOperationId(), kind: "coaching", basis: "per_rider", label: "", amount_cents: "" });
function EstimateForm({ data, write, close }) {
  const [version] = useState(data.version);
  const [items, setItems] = useState(() => data.items.map(item => ({ ...item, key: item.id })));
  const change = (index, key, value) => setItems(rows => rows.map((row, i) => i === index ? { ...row, [key]: value } : row));
  async function save(event) {
    event.preventDefault();
    const lines = items.map(({ kind, basis, label, amount_cents }) => ({ kind, basis, label, amount_cents: Number(amount_cents) }));
    if (await write("put", "/estimate", { version, items: lines }, "Estimate saved.")) close();
  }
  return <form className="space-y-4" onSubmit={save}>
    {items.map((row, i) => <fieldset key={row.key} className="grid gap-3 sm:grid-cols-2">
      <legend>Estimate line {i + 1}</legend>
      <label>Cost type<select value={row.kind} onChange={e => change(i, "kind", e.target.value)}>{kinds.map(k => <option key={k} value={k}>{words(k)}</option>)}</select></label>
      <label>Line label<input maxLength={120} value={row.label} onChange={e => change(i, "label", e.target.value)} /></label>
      <label>Amount in cents<input type="number" min="0" max="10000000" step="1" required value={row.amount_cents} onChange={e => change(i, "amount_cents", e.target.value)} /></label>
      <label>Estimate basis<select value={row.basis} onChange={e => change(i, "basis", e.target.value)}>{bases.map(b => <option key={b} value={b}>{words(b)}</option>)}</select></label>
      <button className="btn-secondary" type="button" onClick={() => setItems(rows => rows.filter((_, j) => i !== j))}>Remove line {i + 1}</button>
    </fieldset>)}
    <div className="flex gap-3 flex-wrap"><button type="button" className="btn-secondary" disabled={items.length >= 30} onClick={() => setItems(rows => [...rows, blank()])}>Add estimate line</button>
      <button className="btn-primary" type="submit">Save estimate</button><button type="button" onClick={close}>Cancel edit</button></div>
  </form>;
}

export default function EventEstimates({ data, event, write }) {
  const [editing, edit] = useState(false);
  const entries = event.entries || event.my_entries || [];
  const name = (id, field) => entries.find(row => row[field + "_id"] === id)?.[field + "_name"];
  return <>
    <p>{data.label}</p>
    {event.can_manage && <Card><h2 className="font-display text-xl">Estimate lines</h2>
      {editing ? <EstimateForm data={data} write={write} close={() => edit(false)} /> : <>
        {data.items.length ? <ul>{data.items.map(item => <li key={item.id}>{item.label} · {words(item.kind)} · {money(item.amount_cents)} · {words(item.basis)}</li>)}</ul>
          : <p>No cost lines are planned.</p>}
        {event.status !== "cancelled" && <button type="button" className="btn-secondary" onClick={() => edit(true)}>Edit estimate</button>}
      </>}
    </Card>}
    {!Object.keys(data.parties).length && <p>No party estimates are available for this event.</p>}
    {Object.entries(data.parties).map(([id, party]) => <Card key={id}>
      <h2 className="font-display text-xl">{name(id, "rider") || "Rider party"}</h2>
      {party.lines.length === 0 ? <p>No cost lines are planned for this party.</p> : <ul>{party.lines.map((line, i) => <li key={i} className="py-2 border-b border-equine-hairline">
        <strong>{line.label} · {money(line.cents)}</strong><p>{words(line.kind)} · {words(line.basis)}</p><p>{line.method}</p>
        <p>Base amount · {money(line.inputs.amount_cents)}{line.inputs.parties != null && " · Parties: " + line.inputs.parties}
          {line.inputs.riders_sharing != null && " · Riders sharing: " + line.inputs.riders_sharing}
          {line.inputs.horse_id && name(line.inputs.horse_id, "horse") && " · " + name(line.inputs.horse_id, "horse")}</p>
      </li>)}</ul>}
      <p className="font-semibold">Estimated total · {money(party.total_cents)}</p>
    </Card>)}
  </>;
}
