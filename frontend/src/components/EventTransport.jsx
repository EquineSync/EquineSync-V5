import React, { useRef, useState } from "react";
import { Card } from "./Primitives";
import EventStaffChoices from "./EventStaffChoices";
import { ObservationForm, StablingForm, TripForm } from "./EventTripForms";
import { wallTime, words } from "./EventSectionPage";

const list = (items, rule) => Array.isArray(items) && items.every(item => item && rule(item));
const text = v => v == null || typeof v === "string";
const textFields = (row, keys) => keys.every(key => text(row[key]));
const horseRow = h => typeof h.horse_id === "string" && Number.isInteger(h.order);
function consistentTrip(trip, refusal) {
  if (!refusal || refusal.suffix.split("/")[2] !== encodeURIComponent(trip.id)) return true;
  if (trip.version < refusal.version) return false;
  if (refusal.code === "trip_cancelled") return trip.cancelled === true;
  // A later correction can legitimately retract a recorded departure.
  return trip.version > refusal.version || trip.status?.departed === true;
}
export function validTransport(data, event, tripRefusal) {
  const observed = status => typeof status?.departed === "boolean" && typeof status?.arrived === "boolean";
  return data?.event_id === event.id && list(data.trips, t =>
    [t.id, t.kind, t.direction, t.label].every(k => typeof k === "string") && text(t.planned_departure_at) && text(t.planned_arrival_at) &&
    (event.can_manage ? Number.isInteger(t.version) && consistentTrip(t, tripRefusal) && textFields(t, ["notes", "responsible_user_id"]) &&
      list(t.load, horseRow) && list(t.checklist, c => typeof c.id === "string" && typeof c.label === "string" && typeof c.done === "boolean" &&
        textFields(c, ["horse_id", "responsible_user_id"])) &&
      list(t.observations, o => typeof o.id === "string" && typeof o.kind === "string" && textFields(o, ["at", "note", "horse_id"])) && observed(t.status) && Array.isArray(t.status.horses_loaded)
      : observed(t) && list(t.my_horses, h => horseRow(h) && typeof h.loaded === "boolean"))) &&
    list(data.stabling, s => typeof s.horse_id === "string" && text(s.stall) && Array.isArray(s.nights) && s.nights.every(text)) &&
    list(data.flags, f => typeof f.code === "string");
}

function Trip({ trip, staff, horses, horseName, personName, manage, writable, write }) {
  const [panel, setPanel] = useState(null);
  const cancellationVersion = useRef(null);
  const [reason, setReason] = useState("");
  const [missingReason, setMissingReason] = useState(false);
  const reasonInput = useRef(null);
  const [correct, setCorrect] = useState(null);
  const close = () => { setPanel(null); setCorrect(null); setReason(""); setMissingReason(false); };
  const suffix = "/trips/" + encodeURIComponent(trip.id);
  const status = manage ? trip.status : trip;
  const load = manage ? trip.load : trip.my_horses;
  const activeTrip = manage && !trip.cancelled;
  function openCancellation() {
    cancellationVersion.current = trip.version;
    setPanel("cancel");
  }
  async function cancel(e) {
    e.preventDefault();
    if (!reason.trim()) {
      setMissingReason(true);
      reasonInput.current?.focus();
      return;
    }
    if (await write("post", suffix + "/cancel", { version: cancellationVersion.current, reason: reason.trim() }, "Trip cancelled.")) close();
  }
  return <Card><h3 className="font-display text-xl">{trip.label}</h3>
    <p>{words(trip.kind)} · {words(trip.direction)}{trip.cancelled && " · Cancelled"}</p>
    <p>Planned departure · {wallTime(trip.planned_departure_at)}</p>
    <p>Planned arrival · {wallTime(trip.planned_arrival_at)}</p>
    <p>{status.departed ? "Departure recorded" : "Departure not recorded"}</p>
    <p>{status.arrived ? "Arrival recorded" : "Arrival not recorded"}</p>
    {manage && <><p>Responsible staff · {personName(trip.responsible_user_id)}</p>{trip.notes && <p>{trip.notes}</p>}</>}
    <ul>{load.map(row => <li key={row.horse_id}>
      Loading order {row.order} · {horseName(row.horse_id)} · {(manage ? status.horses_loaded.includes(row.horse_id) : row.loaded) ? "Recorded loaded" : "Not currently marked loaded"}
    </li>)}</ul>
    {manage && <>
      <h4 className="font-semibold mt-3">Preparation checklist</h4>
      {trip.checklist.length === 0 && <p>No preparation items are planned.</p>}
      <ul>{trip.checklist.map(item => <li key={item.id} className="py-1">
        {item.label} · {item.done ? "Done" : "Open"}{item.horse_id && " · " + horseName(item.horse_id)}
        {item.responsible_user_id && " · " + personName(item.responsible_user_id)}{" "}
        {writable && <button type="button" className="underline" disabled={panel !== null} onClick={() => write("post", suffix + "/checklist/" + encodeURIComponent(item.id),
          { version: trip.version, done: !item.done }, "Checklist updated.")}>Mark {item.label} {item.done ? "open" : "done"}</button>}
      </li>)}</ul>
      <h4 className="font-semibold mt-3">Observations</h4>
      {trip.observations.length === 0 && <p>No physical observations have been recorded.</p>}
      <ul>{trip.observations.map(o => <li key={o.id}>{words(o.kind)} · {wallTime(o.at)}{o.horse_id && " · " + horseName(o.horse_id)}
        {o.corrected_by && " · Superseded"}{o.retracted && " · Retracted"}{o.note && " · " + o.note}{" "}
        {activeTrip && !o.corrected_by && <button type="button" className="underline" disabled={panel !== null} onClick={() => { setCorrect(o); setPanel("observe"); }}>Correct {words(o.kind)} at {wallTime(o.at)}</button>}
      </li>)}</ul>
    </>}
    {activeTrip && <div className="mt-3">
      {panel && <p>Save or cancel this edit before choosing another action for this trip.</p>}
      {!panel && <div className="flex flex-wrap gap-3">
        {writable && <button type="button" className="btn-secondary" onClick={() => setPanel("edit")}>Edit {trip.label}</button>}
        <button type="button" className="btn-secondary" onClick={() => setPanel("observe")}>Record observation for {trip.label}</button>
        {!status.departed && <button type="button" className="btn-secondary" onClick={openCancellation}>Cancel {trip.label}</button>}
      </div>}
      {writable && panel === "edit" && <TripForm {...{ trip, horses, staff, write, close }} />}
      {panel === "observe" && <ObservationForm key={correct?.id || "new"} {...{ trip, horseName, write, close, correct }} />}
      {panel === "cancel" && <form onSubmit={cancel}><label>Reason for cancellation<input required maxLength={500}
        ref={reasonInput} aria-invalid={missingReason} value={reason} onChange={e => { setReason(e.target.value); setMissingReason(false); }} /></label>
        {missingReason && <p role="alert">Enter a reason.</p>}
        <button className="btn-primary" type="submit">Confirm cancellation</button>{" "}<button type="button" onClick={close}>Keep trip</button></form>}
    </div>}
  </Card>;
}

function Transport({ event, data, write, staff = [] }) {
  const [adding, add] = useState(false);
  const [stabling, stable] = useState(null);
  const manage = event.can_manage;
  const writable = manage && event.status !== "cancelled";
  const entries = (manage ? event.entries : event.my_entries) || [];
  const horses = Array.from(new Map(entries.filter(e => e.state === "entered" && e.horse_id).map(e => [e.horse_id, { id: e.horse_id, name: e.horse_name || "Horse name unavailable" }])).values());
  const horseName = id => entries.find(e => e.horse_id === id)?.horse_name || "Horse name unavailable";
  const personName = id => id ? staff.find(s => s.id === id)?.full_name || "Assigned staff member" : "Unassigned";
  return <>
    <h2 className="font-display text-2xl">Trips</h2>
    {data.trips.length === 0 && <p>{manage ? "No transport trips are planned." : "No transport trips are planned for your horses."}</p>}
    {data.trips.map(trip => <Trip key={trip.id} {...{ trip, manage, staff, horses, horseName, personName, writable, write }} />)}
    {writable && (adding ? <Card><h3 className="font-display text-xl">New trip</h3><TripForm {...{ horses, staff, write }} close={() => add(false)} /></Card>
      : <button type="button" className="btn-secondary" onClick={() => add(true)}>Add trip</button>)}
    {manage && data.flags.length > 0 && <Card><h2 className="font-display text-xl">Transport to review</h2>
      <ul>{data.flags.map((f,i) => <li key={i}>{horseName(f.horse_id)} · {words(f.code)}{f.direction && " · " + words(f.direction)}</li>)}</ul></Card>}
    <Card><h2 className="font-display text-xl">Stabling</h2>
      {data.stabling.length === 0 && <p>{manage ? "No stabling is recorded." : "No stabling is recorded for your horses."}</p>}
      <ul>{data.stabling.map(s => <li key={s.horse_id}>{horseName(s.horse_id)} · {s.stall || "Stall not set"} · {s.nights.join(", ") || "Nights not set"}
        {manage && " · " + personName(s.responsible_user_id)}</li>)}</ul>
      {writable && horses.map(h => <div className="py-2" key={h.id}>{stabling === h.id ?
        <StablingForm horse={h} row={data.stabling.find(s => s.horse_id === h.id)} {...{ staff, write }} close={() => stable(null)} /> :
        <button type="button" className="btn-secondary" disabled={stabling !== null} onClick={() => stable(h.id)}>Edit stabling for {h.name}</button>}</div>)}
    </Card>
  </>;
}

export default function EventTransport(props) {
  return props.event.can_manage
    ? <EventStaffChoices scope={props.scope}>{staff => <Transport {...props} staff={staff} />}</EventStaffChoices>
    : <Transport {...props} />;
}
