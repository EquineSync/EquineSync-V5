import React, { useRef, useState } from "react";
import { newOperationId } from "../lib/providerVisits";
import { words } from "./EventSectionPage";

export function PersonSelect({ value, onChange, staff, label = "Responsible staff" }) {
  return <label>{label}<select value={value || ""} onChange={e => onChange(e.target.value || null)}>
    <option value="">Unassigned</option>
    {value && !staff.some(person => person.id === value) && <option value={value}>Current assignee</option>}
    {staff.map(person => <option key={person.id} value={person.id}>{person.full_name || "Barn staff"}</option>)}
  </select></label>;
}
const planOf = trip => ({
  kind: trip?.kind || "trailer", direction: trip?.direction || "to_event", label: trip?.label || "",
  responsible_user_id: trip?.responsible_user_id || null, planned_departure_at: trip?.planned_departure_at || null,
  planned_arrival_at: trip?.planned_arrival_at || null, load: (trip?.load || []).map(h => h.horse_id),
  checklist: (trip?.checklist || []).map(item => ({ id: item.id, label: item.label, horse_id: item.horse_id || null,
    responsible_user_id: item.responsible_user_id || null })), notes: trip?.notes || null,
});
export function TripForm({ trip, horses, staff, write, close }) {
  const [version] = useState(trip?.version);
  const [original] = useState(() => planOf(trip));
  const [plan, setPlan] = useState(original);
  const [newHorse, setNewHorse] = useState("");
  const [itemKeys, setItemKeys] = useState(() => original.checklist.map(item => item.id));
  const departed = trip?.status?.departed;
  const set = (key, value) => setPlan(p => ({ ...p, [key]: value }));
  const setItem = (index, key, value) => set("checklist", plan.checklist.map((item, i) => i === index ? { ...item, [key]: value } : item));
  const horseName = id => horses.find(h => h.id === id)?.name || "Horse on this trip";
  function move(index, step) {
    const order = [...plan.load];
    [order[index], order[index + step]] = [order[index + step], order[index]];
    set("load", order);
  }
  async function submit(e) {
    e.preventDefault();
    const body = trip ? { version } : {};
    for (const [key, value] of Object.entries(plan)) {
      if (!trip || JSON.stringify(original[key]) !== JSON.stringify(value)) body[key] = value;
    }
    const suffix = trip ? "/trips/" + encodeURIComponent(trip.id) : "/trips";
    if (await write(trip ? "patch" : "post", suffix, body, "Trip saved.")) close();
  }
  return <form onSubmit={submit} className="space-y-4">
    <div className="grid gap-3 sm:grid-cols-2">
      <label>Trip label<input required maxLength={120} value={plan.label} onChange={e => set("label", e.target.value)} /></label>
      <label>Trip type<select disabled={departed} value={plan.kind} onChange={e => set("kind", e.target.value)}>
        <option value="trailer">Trailer</option><option value="rider_transport">Rider transport</option><option value="other">Other</option></select></label>
      <label>Direction<select disabled={departed} value={plan.direction} onChange={e => set("direction", e.target.value)}>
        <option value="to_event">To event</option><option value="return">Return</option></select></label>
      <PersonSelect value={plan.responsible_user_id} onChange={value => set("responsible_user_id", value)} staff={staff} />
      <label>Planned departure (barn time)<input type="datetime-local" disabled={departed} value={plan.planned_departure_at || ""} onChange={e => set("planned_departure_at", e.target.value || null)} /></label>
      <label>Planned arrival (barn time)<input type="datetime-local" value={plan.planned_arrival_at || ""} onChange={e => set("planned_arrival_at", e.target.value || null)} /></label>
    </div>
    <p className="text-sm">The group itinerary shows the trip label and planned times.</p>
    <fieldset disabled={departed}><legend>Horse loading order</legend>
      <ol>{plan.load.map((id, index) => <li key={id} className="flex gap-3 items-center">
        {index + 1}. {horseName(id)}
        <button type="button" aria-label={"Move " + horseName(id) + " earlier"} disabled={index === 0} onClick={() => move(index, -1)}>Earlier</button>
        <button type="button" aria-label={"Move " + horseName(id) + " later"} disabled={index === plan.load.length - 1} onClick={() => move(index, 1)}>Later</button>
        <button type="button" disabled={trip?.status?.horses_loaded?.includes(id) || plan.checklist.some(c => c.horse_id === id)} onClick={() => set("load", plan.load.filter(h => h !== id))}>Remove {horseName(id)}</button>
      </li>)}</ol>
      <label>Horse for this trip<select value={newHorse} onChange={e => setNewHorse(e.target.value)}><option value="">Choose an entered horse</option>
        {horses.filter(h => !plan.load.includes(h.id)).map(h => <option key={h.id} value={h.id}>{h.name}</option>)}</select></label>
      <button className="btn-secondary" type="button" disabled={!newHorse || plan.load.length === 12}
        onClick={() => { set("load", [...plan.load, newHorse]); setNewHorse(""); }}>Add to loading order</button>
    </fieldset>
    <fieldset><legend>Preparation checklist</legend>
      {plan.checklist.map((item,i) => <fieldset key={itemKeys[i]} className="grid gap-2 py-2 sm:grid-cols-2"><legend>Item {i + 1}</legend>
        <label>Checklist item<input required maxLength={120} value={item.label} onChange={e => setItem(i, "label", e.target.value)} /></label>
        <label>Checklist horse<select value={item.horse_id || ""} onChange={e => setItem(i, "horse_id", e.target.value || null)}>
          <option value="">Whole trip</option>{plan.load.map(id => <option key={id} value={id}>{horseName(id)}</option>)}</select></label>
        <PersonSelect label="Checklist responsibility" value={item.responsible_user_id} onChange={v => setItem(i, "responsible_user_id", v)} staff={staff} />
        <button type="button" onClick={() => { set("checklist", plan.checklist.filter((_,j) => j !== i)); setItemKeys(keys => keys.filter((_,j) => j !== i)); }}>Remove item {i + 1}</button>
      </fieldset>)}
      <button className="btn-secondary" type="button" disabled={plan.checklist.length >= 40} onClick={() => {
        set("checklist", [...plan.checklist, { label: "", horse_id: null, responsible_user_id: null }]); setItemKeys([...itemKeys, newOperationId()]);
      }}>Add checklist item</button>
    </fieldset>
    <label>Trip notes<textarea value={plan.notes || ""} onChange={e => set("notes", e.target.value || null)} /></label>
    <div className="flex gap-3"><button type="submit" className="btn-primary">Save trip</button><button type="button" onClick={close}>Cancel edit</button></div>
  </form>;
}

export function ObservationForm({ trip, horseName, write, close, correct }) {
  const [version] = useState(trip.version);
  const [kind, setKind] = useState(correct?.kind || "departed");
  const [horse, setHorse] = useState(correct?.horse_id || "");
  const [at, setAt] = useState(correct?.at || "");
  const [note, setNote] = useState("");
  const [missingReason, setMissingReason] = useState(false);
  const reasonInput = useRef(null);
  const [retract, setRetract] = useState(false);
  const onHorse = ["loaded", "unloaded"].includes(kind);
  async function save(e) {
    e.preventDefault();
    if (correct && !note.trim()) {
      setMissingReason(true);
      reasonInput.current?.focus();
      return;
    }
    const body = { version, kind, at, note: note.trim() || null, horse_id: onHorse ? horse : null };
    if (correct) Object.assign(body, { corrects_observation_id: correct.id, retract });
    if (await write("post", "/trips/" + encodeURIComponent(trip.id) + "/observations", body, "Observation saved.")) close();
  }
  return <form onSubmit={save} className="space-y-3">
    <label>Observation<select disabled={Boolean(correct)} value={kind} onChange={e => setKind(e.target.value)}>
      {["loaded", "departed", "arrived", "unloaded"].map(k => <option key={k} value={k}>{words(k)}</option>)}</select></label>
    {onHorse && <label>Observed horse<select required disabled={Boolean(correct)} value={horse} onChange={e => setHorse(e.target.value)}>
      <option value="">Choose horse</option>{trip.load.map(h => <option key={h.horse_id} value={h.horse_id}>{horseName(h.horse_id)}</option>)}</select></label>}
    <label>Observed at (barn time)<input type="datetime-local" required value={at} onChange={e => setAt(e.target.value)} /></label>
    <label>{correct ? "Reason for correction" : "Observation note"}<textarea required={Boolean(correct)} maxLength={500}
      ref={reasonInput} aria-invalid={missingReason} value={note} onChange={e => { setNote(e.target.value); setMissingReason(false); }} /></label>
    {missingReason && <p role="alert">Enter a reason.</p>}
    {correct && <label><input type="checkbox" checked={retract} onChange={e => setRetract(e.target.checked)} /> Retract this observation</label>}
    <button className="btn-primary" type="submit">Save observation</button>{" "}<button type="button" onClick={close}>Cancel edit</button>
  </form>;
}

export function StablingForm({ row, horse, staff, write, close }) {
  const [version] = useState(row?.version || 0);
  const [stall, setStall] = useState(row?.stall || "");
  const [nights, setNights] = useState((row?.nights || []).join(", "));
  const [person, setPerson] = useState(row?.responsible_user_id || null);
  async function save(e) {
    e.preventDefault();
    const body = { version, stall: stall || null, nights: nights.split(",").map(n => n.trim()).filter(Boolean), responsible_user_id: person };
    if (await write("put", "/stabling/" + encodeURIComponent(horse.id), body, "Stabling saved.")) close();
  }
  return <form className="space-y-3" onSubmit={save}>
    <label>Stall<input maxLength={60} value={stall} onChange={e => setStall(e.target.value)} /></label>
    <label>Nights (YYYY-MM-DD, separated by commas)<input value={nights} onChange={e => setNights(e.target.value)} /></label>
    <PersonSelect value={person} onChange={setPerson} staff={staff} />
    <button className="btn-primary" type="submit">Save stabling</button>{" "}<button type="button" onClick={close}>Cancel edit</button>
  </form>;
}
