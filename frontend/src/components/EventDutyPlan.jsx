import React, { useLayoutEffect, useRef, useState } from "react";
import { eventRiders } from "../lib/eventRiderLabels";
import { newOperationId } from "../lib/providerVisits";
import { words } from "./EventSectionPage";

const labels = { none: "This plan does not require attendance agreements.", sections: "Agreed sections", whole_event: "Whole-event attendance" };
export const attendanceLabel = rule => labels[rule] || words(rule);
export function sectionName(sections, key) {
  const section = sections.find(s => s.key === key);
  if (!section) return words(key);
  const matches = sections.filter(s => s.title === section.title);
  return matches.length > 1 ? `${section.title} (section ${matches.indexOf(section) + 1} of ${matches.length})` : section.title;
}

export function DutyPlan({ data, write, close }) {
  const [version] = useState(data.version);
  const [rule, setRule] = useState(data.attendance_rule);
  const [sections, setSections] = useState(() => data.sections.map(s => ({ key: s.key, title: s.title, enabled: s.enabled,
    items: s.items.map(i => ({ formKey: i.id, id: i.id, label: i.label })) })));
  const change = (key, value) => setSections(all => all.map(s => s.key === key ? { ...s, ...value } : s));
  async function save(e) {
    e.preventDefault();
    const body = { version, attendance_rule: rule, sections: sections.map(s => ({ ...s,
      items: s.items.map(i => i.id ? { id: i.id, label: i.label } : { label: i.label }) })) };
    if (await write("put", "/duties/plan", body, "Duty plan saved.")) close();
  }
  return <form onSubmit={save} className="space-y-4">
    <label>Attendance rule<select value={rule} onChange={e => setRule(e.target.value)}>
      {Object.entries(labels).map(([value,name]) => <option key={value} value={value}>{name}</option>)}</select></label>
    {sections.map(s => <fieldset key={s.key} className="space-y-2 border-t py-3"><legend>{sectionName(sections, s.key) || "New section"}</legend>
      <label>Section title<input required maxLength={80} value={s.title} onChange={e => change(s.key, { title: e.target.value })} /></label>
      <label><input type="checkbox" checked={s.enabled} onChange={e => change(s.key, { enabled: e.target.checked })} /> Include {sectionName(sections, s.key)}</label>
      {s.items.map((item,index) => <div key={item.formKey} className="flex gap-3 items-end">
        <label>Duty {index + 1}<input required value={item.label} maxLength={120} onChange={e =>
          change(s.key, { items: s.items.map(i => i.formKey === item.formKey ? { ...i, label: e.target.value } : i) })} /></label>
        <button type="button" onClick={() => change(s.key, { items: s.items.filter(i => i.formKey !== item.formKey) })}>Remove duty {index + 1}</button>
      </div>)}
      <button type="button" className="btn-secondary" disabled={s.items.length >= 30} onClick={() => change(s.key,
        { items: [...s.items, { formKey: newOperationId(), label: "" }] })}>Add duty to {sectionName(sections, s.key) || "section"}</button>
    </fieldset>)}
    <div className="flex gap-3 flex-wrap">
      <button type="button" className="btn-secondary" disabled={sections.length >= 10} onClick={() => setSections(rows => [...rows,
        { key: "s_" + newOperationId().toLowerCase().replaceAll("-", "_").slice(0, 35), title: "", enabled: true, items: [] }])}>Add section</button>
      <button type="submit" className="btn-primary">Save duty plan</button><button type="button" onClick={close}>Cancel edit</button>
    </div>
  </form>;
}

export function Attendance({ data, event, roster = eventRiders(event.entries), write }) {
  const [rider, setRider] = useState("");
  const [scope, setScope] = useState("whole_event");
  const [sections, setSections] = useState([]);
  const previousRule = useRef(data.attendance_rule);
  const [chooseAgain, setChooseAgain] = useState(false);
  useLayoutEffect(() => {
    if (previousRule.current !== data.attendance_rule) {
      previousRule.current = data.attendance_rule;
      setRider("");
      setScope("whole_event");
      setSections([]);
      setChooseAgain(true);
    } else if (data.attendance_rule === "sections") {
      const enabled = new Set(data.sections.filter(s => s.enabled).map(s => s.key));
      setSections(previous => previous.every(key => enabled.has(key)) ? previous : previous.filter(key => enabled.has(key)));
    }
  }, [data.attendance_rule, data.sections]);
  const riders = Array.from(roster.values()).filter(person => person.placed);
  const recorded = Object.entries(data.agreements || {});
  async function save(e) {
    e.preventDefault();
    if (await write("post", "/duties/attendance", { version: data.version, rider_id: rider, scope,
      ...(scope === "sections" ? { sections } : {}) }, "Attendance recorded.")) {
      setRider(""); setSections([]); setScope("whole_event");
    }
  }
  return <>
    {recorded.length === 0 ? <p>No attendance agreements are recorded.</p> : <ul>{recorded.map(([id, a]) => {
      const person = roster.get(id);
      return <li key={id}>{person?.label || "Rider name unavailable"} · {words(a.scope)}{a.sections?.length > 0 && " · " + a.sections.map(k => sectionName(data.sections, k)).join(", ")}
      {a.fee_terms_version != null && " · Agreed terms version " + a.fee_terms_version}{" "}
      {person?.name && <button className="underline" type="button" onClick={() => write("post", "/duties/attendance", { version: data.version, rider_id: id, scope: "withdrawn" },
        "Attendance withdrawn.")}>Withdraw agreement for {person.label}</button>}</li>;
    })}</ul>}
    {data.fee_terms && recorded.some(([id]) => roster.get(id)?.name) && <p>Staff cannot record this agreement again after withdrawal.</p>}
    {chooseAgain && <p role="status">The attendance rule changed; choose again.</p>}
    {!data.fee_terms && data.attendance_rule !== "none" && riders.length > 0 && <form onSubmit={save} className="space-y-2">
      <label>Rider attending<select required value={rider} onChange={e => { setRider(e.target.value); setChooseAgain(false); }}><option value="">Choose rider</option>
        {riders.map(r => <option key={r.id} value={r.id}>{r.label}</option>)}</select></label>
      <label>Agreed attendance<select value={scope} onChange={e => setScope(e.target.value)}><option value="whole_event">Whole event</option>
        {data.attendance_rule === "sections" && <option value="sections">Selected sections</option>}</select></label>
      {scope === "sections" && data.sections.filter(s => s.enabled).map(s => <label key={s.key}><input type="checkbox" checked={sections.includes(s.key)}
        onChange={e => setSections(keys => e.target.checked ? [...keys, s.key] : keys.filter(k => k !== s.key))} />{sectionName(data.sections, s.key)}</label>)}
      <button className="btn-primary" type="submit" disabled={!rider || (scope === "sections" && !sections.length)}>Record attendance</button>
    </form>}
  </>;
}
