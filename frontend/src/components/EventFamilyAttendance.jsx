import React, { useState } from "react";
import { isRecord } from "../hooks/useWidgetRead";
import { words } from "./EventSectionPage";
import { sectionName } from "./EventDutyPlan";

// FF-17-R009 (#1733): the server says, for each of the reader's riders, whether they may read the work-fee terms,
// whether they may agree to attendance now, and whether they are an adult rider who hasn't taken over their own billing.
// An answer without that offers nothing. The server lets only a reader of the terms agree to them, so an answer that lets
// someone agree to terms they may not read is refused too.
export const validFamilyTerms = data =>
  (data.fee_terms == null || (isRecord(data.fee_terms) && typeof data.fee_terms.reference === "string" && Number.isInteger(data.fee_terms.version))) &&
  (data.fee_terms_withheld === undefined || typeof data.fee_terms_withheld === "boolean") &&
  (data.my_riders === undefined || (isRecord(data.my_riders) && Object.values(data.my_riders).every(access =>
    isRecord(access) && typeof access.may_read_fee_terms === "boolean" && typeof access.may_sign === "boolean" &&
    (access.may_read_fee_terms || !access.may_sign) &&
    (access.needs_own_billing === undefined || typeof access.needs_own_billing === "boolean")))) &&
  (data.withdrawal_blocked === undefined || (isRecord(data.withdrawal_blocked) &&
    Object.values(data.withdrawal_blocked).every(why => typeof why === "string")));

export function familyTermsFields({ fee_terms, fee_terms_withheld, my_riders, my_agreements, withdrawal_blocked }) {
  const access = Object.entries(my_riders || {});
  const reads = access.some(([, rider]) => rider.may_read_fee_terms);
  return {
    fee_terms: reads && fee_terms ? { reference: fee_terms.reference, version: fee_terms.version } : undefined,
    fee_terms_withheld: my_riders ? fee_terms_withheld === true : undefined,
    my_riders: my_riders && Object.fromEntries(access.map(([id, { may_read_fee_terms, may_sign, needs_own_billing }]) => [id, { may_read_fee_terms, may_sign, needs_own_billing }])),
    my_agreements: Object.fromEntries(Object.entries(my_agreements).map(([id, { scope, sections, fee_terms_version }]) => [id, {
      scope, sections, fee_terms_version: my_riders?.[id]?.may_read_fee_terms ? fee_terms_version : undefined }])),
    withdrawal_blocked: withdrawal_blocked ? { ...withdrawal_blocked } : undefined,
  };
}

// The server counts an agreement only for the current terms, and only a whole-event one when the event asks for that.
const counts = (agreement, { fee_terms, attendance_rule }) => Boolean(agreement) &&
  (!fee_terms || agreement.fee_terms_version === fee_terms.version) &&
  (attendance_rule !== "whole_event" || agreement.scope === "whole_event");

function AgreeForm({ id, name, data, write }) {
  const [scope, setScope] = useState("whole_event");
  const [sections, setSections] = useState([]);
  const [read, setRead] = useState(false);
  const terms = data.fee_terms;
  function save(e) {
    e.preventDefault();
    return write("post", "/duties/attendance", { version: data.version, rider_id: id, scope,
      ...(scope === "sections" ? { sections } : {}), ...(terms ? { fee_terms_version: terms.version } : {}) },
    "Attendance agreed for " + name + ".");
  }
  return <form className="space-y-2" onSubmit={save} aria-label={"Agree attendance for " + name}>
    {data.attendance_rule === "sections" ? <label>What {name} will attend<select value={scope} onChange={e => setScope(e.target.value)}>
      <option value="whole_event">Whole event</option><option value="sections">Selected sections</option></select></label>
      : <p>This event asks {name} to attend the whole event.</p>}
    {scope === "sections" && data.sections.map(s => <label key={s.key}><input type="checkbox" checked={sections.includes(s.key)}
      onChange={e => setSections(keys => e.target.checked ? [...keys, s.key] : keys.filter(key => key !== s.key))} />{sectionName(data.sections, s.key)}</label>)}
    {terms && <label><input type="checkbox" checked={read} onChange={e => setRead(e.target.checked)} />
      I have read the work-fee terms, version {terms.version}, and agree to them for {name}.</label>}
    <button type="submit" className="btn-primary" disabled={(terms && !read) || (scope === "sections" && sections.length === 0)}>Agree for {name}</button>
  </form>;
}

function RiderAttendance({ id, person, data, cancelled, write }) {
  const name = person.label;
  const access = data.my_riders?.[id];
  const agreement = data.my_agreements[id];
  const reads = access?.may_read_fee_terms === true;
  // Whether the agreement is for the current terms and rule. Only a reader of the terms is asked about it, and only a
  // reader may sign (an answer otherwise is refused above), so a reader who may not read the terms is never judged by it:
  // for them the agreement stands, and the person who agrees for the rider is the one asked to agree again.
  const current = counts(agreement, data);
  // The server names the duties that stop a withdrawal, including ones in sections switched off since. An older answer
  // without that leaves the duties this reader can see.
  const blocked = data.withdrawal_blocked ? data.withdrawal_blocked[id]
    : data.my_duties.some(duty => duty.rider_id === id) ? "assigned_duty" : undefined;
  const asks = data.attendance_rule !== "none" && !cancelled;
  return <li className="space-y-2">
    <p>{agreement ? <>{name} · {words(agreement.scope)}
      {agreement.sections?.length > 0 && " · " + agreement.sections.map(key => sectionName(data.sections, key)).join(", ")}
      {agreement.fee_terms_version != null && " · Agreed terms version " + agreement.fee_terms_version}</>
      : name + " · Not agreed yet"}</p>
    {access && <>
      {agreement && !current && reads && asks && <p>The event’s terms or attendance rule changed. Review them and agree again for {name}.</p>}
      {asks && !current && access.may_sign && <AgreeForm key={data.attendance_rule + ":" + data.fee_terms?.version} {...{ id, name, data, write }} />}
      {asks && !current && reads && !access.may_sign && <p>{name} needs an entered or waitlisted place before you can agree.</p>}
      {asks && !reads && (!agreement || access.needs_own_billing) &&
        <p>A guardian agrees for a rider until the rider is an adult and has taken over their own billing.
          {access.needs_own_billing && " Ask your barn to send you a billing responsibility. You accept it on My Bills."}</p>}
      {agreement && reads && !cancelled && (blocked === "recorded_duty"
        ? <p>{name} has a recorded duty at this event, so this agreement can’t be withdrawn.</p>
        : blocked ? <p>{name} has assigned duties. Ask the trainer to unassign them before you withdraw this agreement.</p>
        : <button type="button" className="btn-secondary" onClick={() => write("post", "/duties/attendance",
          { version: data.version, rider_id: id, scope: "withdrawn" }, "Attendance withdrawn for " + name + ".")}>Withdraw agreement for {name}</button>)}
    </>}
  </li>;
}

export default function EventFamilyAttendance({ data, event, roster, write }) {
  const people = Array.from(roster.values()).filter(({ id }) => data.my_agreements[id] || (data.my_riders?.[id] && data.attendance_rule !== "none"));
  return <>
    {data.fee_terms && <p>Work-fee terms · {data.fee_terms.reference} · Version {data.fee_terms.version}</p>}
    {data.fee_terms_withheld && <p>This event has work-fee terms. Only the person who agrees to them for the rider can read them.</p>}
    {people.length > 0 && <ul className="space-y-4">{people.map(person => <RiderAttendance key={person.id} id={person.id}
      cancelled={event.status === "cancelled"} {...{ person, data, write }} />)}</ul>}
  </>;
}
