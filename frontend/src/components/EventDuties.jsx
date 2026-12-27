import React, { useState } from "react";
import { Card } from "./Primitives";
import EventStaffChoices from "./EventStaffChoices";
import { words } from "./EventSectionPage";
import { Attendance, attendanceLabel, DutyPlan, sectionName } from "./EventDutyPlan";
import EventFamilyAttendance, { familyTermsFields, validFamilyTerms } from "./EventFamilyAttendance";
import { distinguishLabels, eventRiders } from "../lib/eventRiderLabels";

import { isRecord, isText, isTextList } from "../hooks/useWidgetRead";

const agreementsOK = rows => isRecord(rows) && Object.values(rows).every(a => isRecord(a) &&
  ["whole_event", "sections"].includes(a.scope) && isTextList(a.sections) &&
  (a.fee_terms_version == null || Number.isInteger(a.fee_terms_version)));
const sectionsOK = data => Array.isArray(data.sections) && data.sections.every(s => s && typeof s.key === "string" && typeof s.title === "string");
const itemOK = item => item && typeof item.id === "string" && typeof item.label === "string" && ["open", "done", "not_done"].includes(item.status);
export function validDuties(data, event) {
  if (data?.event_id !== event.id || !Number.isInteger(data.version) || !["none", "sections", "whole_event"].includes(data.attendance_rule) || !sectionsOK(data)) return false;
  if (event.can_manage) return agreementsOK(data.agreements) &&
    (data.fee_terms == null || (typeof data.fee_terms.reference === "string" && Number.isInteger(data.fee_terms.version))) &&
    data.sections.every(s => typeof s.enabled === "boolean" && Array.isArray(s.items) && s.items.every(i => itemOK(i) && isText(i.evidence) &&
      (i.assignee == null || (isRecord(i.assignee) && (typeof i.assignee.rider_id === "string" || typeof i.assignee.user_id === "string")))));
  return agreementsOK(data.my_agreements) && validFamilyTerms(data) && Array.isArray(data.my_duties) &&
    data.my_duties.every(i => itemOK(i) && typeof i.rider_id === "string" && typeof i.section === "string");
}
export function dutyFields(data, event) {
  if (event.can_manage) return data;
  return { event_id: data.event_id, version: data.version, attendance_rule: data.attendance_rule,
    sections: data.sections.map(({ key, title }) => ({ key, title })),
    my_duties: data.my_duties.map(({ id, rider_id, section, label, status }) => ({ id, rider_id, section, label, status })),
    ...familyTermsFields(data) };
}
const itemPath = id => "/duties/items/" + encodeURIComponent(id);

function Assignment({ data, section, item, riders, staff, write, close }) {
  const [version] = useState(data.version);
  const sel = item.assignee;
  const original = sel?.rider_id ? "rider:" + sel.rider_id : sel?.user_id ? "staff:" + sel.user_id : "";
  const [value, setValue] = useState(original);
  const eligible = riders.filter(r => {
    const a = data.agreements[r.id];
    return a && data.attendance_rule !== "none" && (!data.fee_terms || a.fee_terms_version === data.fee_terms.version) &&
      (a.scope === "whole_event" || (data.attendance_rule !== "whole_event" && a.sections?.includes(section.key)));
  });
  async function save(e) {
    e.preventDefault();
    const assignee = !value ? null : value.startsWith("rider:") ? { rider_id: value.slice(6) } : { user_id: value.slice(6) };
    if (await write("post", itemPath(item.id) + "/assign", { version, assignee }, "Assignment saved.")) close();
  }
  return <form className="space-y-2" onSubmit={save}>
    <label>Assignee<select value={value} onChange={e => setValue(e.target.value)}><option value="">Unassigned</option>
      {original && !eligible.some(r => r.id === sel.rider_id) && !staff.some(s => s.id === sel.user_id) && <option value={original}>Current assignee</option>}
      {eligible.map(r => <option key={r.id} value={"rider:" + r.id}>{r.label} · rider</option>)}
      {staff.map(s => <option key={s.id} value={"staff:" + s.id}>{s.full_name || "Barn staff"} · staff</option>)}
    </select></label>
    <button type="submit" className="btn-primary">Save assignment</button>{" "}<button type="button" onClick={close}>Cancel edit</button>
  </form>;
}

function Outcome({ data, item, write, close }) {
  const [version] = useState(data.version);
  const [status, setStatus] = useState(item.status === "not_done" ? "not_done" : "done");
  const [note, setNote] = useState(item.evidence || "");
  async function submit(e) {
    e.preventDefault();
    if (await write("post", itemPath(item.id) + "/outcome", { version, status, evidence: note || null }, "Outcome saved.")) close();
  }
  return <form onSubmit={submit} className="space-y-2">
    <label>Outcome<select value={status} onChange={e => setStatus(e.target.value)}><option value="done">Done</option><option value="not_done">Not done</option></select></label>
    <label>Outcome note<textarea maxLength={500} required={status === "not_done"} value={note} onChange={e => setNote(e.target.value)} /></label>
    <button type="submit" className="btn-primary">Save outcome</button>{" "}<button type="button" onClick={close}>Cancel edit</button>
  </form>;
}

function DutyItem({ data, item, event, section, riders, staff, familyRider, outcomeLabel = item.label, write }) {
  const [editing, edit] = useState("");
  const manage = event.can_manage;
  const subject = manage ? riders.find(r => r.id === item.assignee?.rider_id)?.label || staff.find(s => s.id === item.assignee?.user_id)?.full_name :
    familyRider;
  const matches = manage ? 0 : data.sections.filter(s => s.title === item.section).length;
  const close = () => edit("");
  return <li className="py-3 border-b border-equine-hairline">
    <strong>{item.label}</strong><p>Status · {words(item.status)}</p>
    {!manage && <p>{item.section}{matches > 1 && " (one of " + matches + " sections with this name)"}</p>}
    {manage ? <p>{item.assignee ? subject || "Assigned" : "Unassigned"}</p> : subject && <p>{subject}</p>}
    {manage && item.evidence && <p>Outcome note · {item.evidence}</p>}
    {editing === "assign" ? <Assignment {...{ data, section, item, riders, staff, write, close }} /> :
      editing === "outcome" ? <Outcome {...{ data, item, write, close }} /> : <div className="flex flex-wrap gap-3">
        {manage && section.enabled && event.status !== "cancelled" && item.status === "open" && <button type="button" className="btn-secondary" onClick={() => edit("assign")}>Assign {item.label}</button>}
        {(manage ? Boolean(item.assignee) : item.status === "open") && <button type="button" className="btn-secondary" onClick={() => edit("outcome")}>Record outcome for {outcomeLabel}</button>}
      </div>}
  </li>;
}

function Duties({ data, event, write, staff = [] }) {
  const [editing, edit] = useState(false);
  const manage = event.can_manage;
  const roster = eventRiders(manage ? event.entries : event.my_entries);
  const riders = Array.from(roster.values()).filter(person => person.placed);
  const familyDuties = manage ? [] : distinguishLabels(data.my_duties.map(item => ({
    item, label: item.label, context: roster.get(item.rider_id)?.label,
  })), "duty");
  return <>
    <Card><h2 className="font-display text-xl">Attendance</h2><p>{attendanceLabel(data.attendance_rule)}</p>
      {manage ? <>
        {data.fee_terms && <><p>Work-fee terms · {data.fee_terms.reference} · Version {data.fee_terms.version}</p>
          {data.attendance_rule !== "none" && <p>The rider or their family accepts the work-fee terms on this page. For a child, that is their guardian. For an
            adult rider, it is the rider or the account the barn bills for them, and a guardian who still pays for them. A
            rider whose guardian still agrees for them waits until they have taken over their own billing.</p>}</>}
        <Attendance {...{ data, event, roster, write }} />
      </> : <EventFamilyAttendance {...{ data, event, roster, write }} />}
    </Card>
    {manage && event.status !== "cancelled" && <Card>{editing ? <DutyPlan {...{ data, write }} close={() => edit(false)} /> :
      <button type="button" className="btn-secondary" onClick={() => edit(true)}>Edit duty plan</button>}</Card>}
    {!manage && data.my_duties.length === 0 && <p>No duties are assigned to you or your riders.</p>}
    {data.sections.length === 0 && manage && <p>No duty sections are planned.</p>}
    {!manage && data.my_duties.length > 0 && <Card><h2 className="font-display text-xl">Your Duties</h2>
      <ul>{familyDuties.map(({ item, label, context }) => <DutyItem key={item.id} familyRider={context}
        outcomeLabel={label} {...{ data, item, event, write }} />)}</ul></Card>}
    {data.sections.map(section => <Card key={section.key}>
      <h2 className="font-display text-xl">{sectionName(data.sections, section.key)}</h2>
      {manage && !section.enabled && <p>Omitted</p>}
      {manage && <ul>{section.items.map(item => <DutyItem key={item.id} {...{ data, item, event, section, riders, staff, write }} />)}</ul>}
    </Card>)}
  </>;
}
export default function EventDuties(props) {
  return props.event.can_manage ? <EventStaffChoices scope={props.scope}>{staff => <Duties {...props} staff={staff} />}</EventStaffChoices> : <Duties {...props} />;
}
