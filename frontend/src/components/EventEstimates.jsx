import { newOperationId } from "../lib/providerVisits";
import React, { useState } from "react";
import { Card } from "./Primitives";
import { Nomination } from "./EventEstimateReview";
import EventFamilyLimit from "./EventFamilyLimit";
import SharedAllocation from "./SharedAllocation";
import { dollarHelp, eventCents, eventDollars, eventMoney as money } from "../lib/eventMoney";
import { words } from "./EventSectionPage";

const kinds = ["coaching", "hauling", "stalls", "preparation", "other"];
const bases = ["per_rider", "per_horse", "shared"];
const isCents = value => Number.isSafeInteger(value) && value >= 0;
const isObject = value => value && typeof value === "object" && !Array.isArray(value);
const isIdList = value => Array.isArray(value) && value.every(id => typeof id === "string");
const validAmount = line => line && kinds.includes(line.kind) && bases.includes(line.basis) && typeof line.label === "string";
export function validEstimate(data, event) {
  return data?.event_id === event.id && typeof data.label === "string" && Number.isInteger(data.version) &&
    data.parties && !Array.isArray(data.parties) && typeof data.parties === "object" &&
    Object.values(data.parties).every(party => isCents(party?.total_cents) && Array.isArray(party.lines) &&
      party.lines.every(line => validAmount(line) && isCents(line.cents) && isCents(line.inputs?.amount_cents) && typeof line.method === "string")) &&
    (event.can_manage ? Array.isArray(data.items) && data.items.every(line => validAmount(line) && isCents(line.amount_cents)) &&
        // FF-36-R006: the server returns a shared limit only to that rider's own trainer.
        (data.shared_budgets === undefined || (isObject(data.shared_budgets) && Object.values(data.shared_budgets).every(isCents)))
      : isObject(data.my_budgets) &&
        Object.values(data.my_budgets).every(budget => isCents(budget?.max_cents) && typeof budget.share_with_trainer === "boolean") &&
        (data.trainer_linked === undefined || isIdList(data.trainer_linked)) &&
        // FF-17-R006 (issue 1764): each rider's limit has its own version, and the family read says which riders are adults.
        (data.limit_versions === undefined || (isObject(data.limit_versions) && Object.values(data.limit_versions).every(n => Number.isSafeInteger(n) && n >= 0))) &&
        (data.adult_riders === undefined || isIdList(data.adult_riders)));
}

export function estimateFields({ event_id, version, label, parties, items, my_budgets, shared_budgets, trainer_linked, limit_versions, adult_riders, nomination_parties,
  can_preview_shared_allocation, shared_allocations, shared_allocation_parties }, event) {
  const estimate = { event_id, version, label, parties };
  if (Array.isArray(nomination_parties)) estimate.nomination_parties = nomination_parties.filter(id => typeof id === "string");
  if (event.can_manage && can_preview_shared_allocation === true && Array.isArray(shared_allocations)) {
    estimate.can_preview_shared_allocation = true;
    estimate.shared_allocations = shared_allocations.filter(row => typeof row?.id === "string" &&
      typeof row.label === "string" && Number.isInteger(row.version)).map(({ id, version, label }) => ({ id, version, label }));
    if (shared_allocation_parties !== undefined) {
      estimate.shared_allocation_parties = Array.isArray(shared_allocation_parties) &&
        shared_allocation_parties.every(p => typeof p?.rider_id === "string" && typeof p.rider_name === "string")
        ? shared_allocation_parties.map(({ rider_id, rider_name, entry_ids }) => ({
          rider_id, rider_name, entry_ids: Array.isArray(entry_ids) && entry_ids.every(id => typeof id === "string") ? entry_ids : undefined,
        })) : null;
    }
  }
  if (event.can_manage) return { ...estimate, items, shared_budgets: { ...(shared_budgets || {}) } };
  const limits = Object.entries(my_budgets).map(([id, { max_cents, share_with_trainer }]) => [id, { max_cents, share_with_trainer }]);
  // With no answer about a trainer, no share is offered: a share nobody sees would promise something that doesn't happen.
  return { ...estimate, my_budgets: Object.fromEntries(limits), trainer_linked: [...(trainer_linked || [])],
    ...(limit_versions && { limit_versions: { ...limit_versions } }), ...(adult_riders && { adult_riders: [...adult_riders] }) };
}

// FF-36-R006: a family's limit, shown only to the trainer the server says it was shared with.
function SharedLimit({ name, cents }) {
  return <section className="mt-4 space-y-1">
    <p className="font-semibold">Shared spending limit · {money(cents)}</p>
    {/* Shared by the rider's family, or by an adult rider for themselves (adult_payer_riders). */}
    <p>This limit was shared with you as {name || "this rider"}’s trainer.
      It doesn’t authorise spending or set a cap.</p>
  </section>;
}

const blank = () => ({ key: newOperationId(), kind: "coaching", basis: "per_rider", label: "", dollars: "" });
function EstimateForm({ data, write, close }) {
  const [version] = useState(data.version);
  const [items, setItems] = useState(() => data.items.map(item => ({ ...item, key: item.id, dollars: eventDollars(item.amount_cents) })));
  const [error, setError] = useState("");
  const change = (index, key, value) => setItems(rows => rows.map((row, i) => i === index ? { ...row, [key]: value } : row));
  async function save(event) {
    event.preventDefault();
    const lines = items.map(({ kind, basis, label, dollars }) => ({ kind, basis, label, amount_cents: eventCents(dollars) }));
    if (lines.some(line => line.amount_cents === null)) { setError(dollarHelp); return; }
    if (await write("put", "/estimate", { version, items: lines }, "Estimate saved.")) close();
  }
  return <form className="space-y-4" onSubmit={save}>
    {items.map((row, i) => <fieldset key={row.key} className="grid gap-3 sm:grid-cols-2">
      <legend>Estimate line {i + 1}</legend>
      <label>Cost type<select value={row.kind} onChange={e => change(i, "kind", e.target.value)}>{kinds.map(k => <option key={k} value={k}>{words(k)}</option>)}</select></label>
      <label>Line label<input maxLength={120} value={row.label} onChange={e => change(i, "label", e.target.value)} /></label>
      <label>Amount in dollars<input type="text" inputMode="decimal" required value={row.dollars}
        onChange={e => { change(i, "dollars", e.target.value); setError(""); }} /></label>
      <label>Estimate basis<select value={row.basis} onChange={e => change(i, "basis", e.target.value)}>{bases.map(b => <option key={b} value={b}>{words(b)}</option>)}</select></label>
      <button className="btn-secondary" type="button" onClick={() => setItems(rows => rows.filter((_, j) => i !== j))}>Remove line {i + 1}</button>
    </fieldset>)}
    {error && <p role="alert">{error}</p>}
    <div className="flex gap-3 flex-wrap"><button type="button" className="btn-secondary" disabled={items.length >= 30} onClick={() => setItems(rows => [...rows, blank()])}>Add estimate line</button>
      <button className="btn-primary" type="submit">Save estimate</button><button type="button" onClick={close}>Cancel edit</button></div>
  </form>;
}

export default function EventEstimates({ data, event, write, scope }) {
  const [editing, edit] = useState(false);
  const [editingLimit, setEditingLimit] = useState(null);
  const parties = new Map(Object.entries(data.parties));
  const budgets = new Map(Object.entries(data.my_budgets || {}));
  const shared = new Map(Object.entries(data.shared_budgets || {}));
  const linked = new Set(data.trainer_linked || []);
  const partyIds = new Set([...parties.keys(), ...budgets.keys(), ...shared.keys()]);
  const entries = (event.can_manage ? event.entries : event.my_entries) || [];
  const name = (id, field) => entries.find(row => row[field + "_id"] === id)?.[field + "_name"];
  return <>
    <p>{data.label}</p>
    {event.can_manage && <Card><h2 className="font-display text-xl">Estimate Lines</h2>
      {editing ? <EstimateForm data={data} write={write} close={() => edit(false)} /> : <>
        {data.items.length ? <ul>{data.items.map(item => <li key={item.id}>{item.label} · {words(item.kind)} · {money(item.amount_cents)} · {words(item.basis)}</li>)}</ul>
          : <p>No cost lines are planned.</p>}
        {event.status !== "cancelled" && <button type="button" className="btn-secondary" onClick={() => edit(true)}>Edit estimate</button>}
      </>}
    </Card>}
    {event.can_manage && data.can_preview_shared_allocation && scope.user?.role === "trainer" &&
      <SharedAllocation key={JSON.stringify([event.id, event.version, data.shared_allocation_parties])}
        event={event} data={data} scope={scope} />}
    {parties.size === 0 && <p>No party estimates are available for this event.</p>}
    {Array.from(partyIds, id => {
      const party = parties.get(id);
      const riderName = name(id, "rider");
      return <Card key={id}>
        <h2 className="font-display text-xl">{riderName || "Rider Party"}</h2>
        {party && (party.lines.length === 0 ? <p>No cost lines are planned for this party.</p> : <ul>{party.lines.map((line, i) => <li key={i} className="py-2 border-b border-equine-hairline">
          <strong>{line.label} · {money(line.cents)}</strong><p>{words(line.kind)} · {words(line.basis)}</p><p>{line.method}</p>
          <p>Base amount · {money(line.inputs.amount_cents)}{line.inputs.parties != null && " · Parties: " + line.inputs.parties}
            {line.inputs.riders_sharing != null && " · Riders sharing: " + line.inputs.riders_sharing}
            {line.inputs.horse_id && name(line.inputs.horse_id, "horse") && " · " + name(line.inputs.horse_id, "horse")}</p>
        </li>)}</ul>)}
        {party && <p className="font-semibold">Estimated total · {money(party.total_cents)}</p>}
        {data.nomination_parties?.includes(id) && <Nomination eventId={event.id} riderId={id} scope={scope} />}
        {event.can_manage && shared.has(id) && <SharedLimit name={riderName} cents={shared.get(id)} />}
        {!event.can_manage && <EventFamilyLimit riderId={id} name={riderName || "this rider"} budget={budgets.get(id)} canShare={linked.has(id)}
          version={data.version} limitVersion={data.limit_versions?.[id]} adult={data.adult_riders ? data.adult_riders.includes(id) : undefined}
          editing={editingLimit} setEditing={setEditingLimit} write={write} />}
      </Card>;
    })}
  </>;
}
