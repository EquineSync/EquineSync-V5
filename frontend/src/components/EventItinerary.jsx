import React from "react";
import { Card } from "./Primitives";
import { wallTime, words } from "./EventSectionPage";

const rows = (value, fn) => Array.isArray(value) && value.every(row => row && typeof row === "object" && fn(row));
const text = value => value == null || typeof value === "string";
const texts = (row, keys) => keys.every(key => text(row[key]));
const textList = value => Array.isArray(value) && value.every(text);
const trip = row => texts(row, ["label", "direction", "planned_departure_at", "planned_arrival_at"]);
function validPersonal(mine) {
  return mine && rows(mine.entries, r => typeof r.entry_id === "string" && texts(r, ["rider_name", "horse_name", "division", "state", "guardian_review"]) &&
    (!r.ride_time || texts(r.ride_time, ["at", "ring", "source_version"]))) &&
    rows(mine.duties, d => texts(d, ["section", "label", "status"])) &&
    rows(mine.trips, t => trip(t) && rows(t.my_horses, h => text(h.horse_name) && Number.isInteger(h.order))) &&
    rows(mine.stabling, r => texts(r, ["horse_name", "stall"]) && textList(r.nights)) &&
    rows(mine.documents, r => typeof r.entry_id === "string" && rows(r.requirements, q => texts(q, ["key", "purpose", "kind", "state"])));
}
export function validItinerary(data, event) {
  const group = data?.group;
  return group?.event?.id === event.id && typeof data.itinerary_version === "string" &&
    texts(group.event, ["start_date", "end_date", "location"]) && text(group.attendance_rule) &&
    textList(group.divisions) && textList(group.duty_sections) && rows(group.trips, trip) &&
    (group.roster == null || rows(group.roster, r => texts(r, ["rider_name", "division"]))) &&
    (event.can_manage ? data.personal == null : validPersonal(data.personal)) &&
    typeof data.location_sharing?.consented === "boolean" && typeof data.location_sharing.note === "string";
}
function Trips({ trips, personal = false }) {
  return trips.length ? <ul>{trips.map((t, i) => <li key={i} className="py-2">
    {t.label} · {words(t.direction)}{t.cancelled && " · Cancelled"}
    <p>Planned departure · {wallTime(t.planned_departure_at)} · Planned arrival · {wallTime(t.planned_arrival_at)}</p>
    {personal && t.my_horses?.map((h, index) => <p key={index}>Planned loading order {h.order} · {h.horse_name || "Horse name unavailable"}</p>)}
  </li>)}</ul> : <p>{personal ? "No trips are planned for your horses." : "No trips are planned."}</p>;
}

export default function EventItinerary({ data, event, write }) {
  const { group, personal, location_sharing: location } = data;
  const acknowledged = data.itinerary_version === data.acknowledged_version;
  return <>
    <Card><section aria-label="Group itinerary"><h2 className="font-display text-xl">Group itinerary</h2>
      {group.event.status === "cancelled" && event.status !== "cancelled" && <p>This event is cancelled.</p>}
      <p>{[group.event.start_date, group.event.end_date !== group.event.start_date && group.event.end_date, group.event.location].filter(Boolean).join(" · ")}</p>
      {!!group.divisions.length && <p>Divisions · {group.divisions.join(", ")}</p>}
      <p>Attendance rule · {words(group.attendance_rule)}</p>
      {!!group.duty_sections.length && <p>Duty sections · {group.duty_sections.join(", ")}</p>}
      <Trips trips={group.trips} />
      {group.roster?.length > 0 && <ul>{group.roster.map((r, i) => <li key={i}>{r.rider_name} · {r.division}</li>)}</ul>}
    </section></Card>
    {personal && <Card><section aria-label="Your itinerary"><h2 className="font-display text-xl">Your itinerary</h2>
      {personal.entries.length === 0 && <p>No entries are on your itinerary.</p>}
      {personal.entries.map(row => <div key={row.entry_id} className="py-2">
        <strong>{[row.rider_name, row.horse_name, row.division].filter(Boolean).join(" · ")}</strong><p>{words(row.state)}</p>
        {row.guardian_review && <p>Guardian review · {words(row.guardian_review)}</p>}
        {row.ride_time && <p>Ride time · {wallTime(row.ride_time.at)} · {row.ride_time.ring} · {row.ride_time.source_version}</p>}
        {personal.documents.find(d => d.entry_id === row.entry_id)?.requirements.map(req => <p key={req.key}>{req.purpose || words(req.kind)} · {words(req.state)}</p>)}
      </div>)}
      <Trips trips={personal.trips} personal />
      {personal.stabling.map((s,i) => <p key={i}>{s.horse_name || "Horse"} · {s.stall || "Stall not set"} · {(s.nights || []).join(", ")}</p>)}
      {personal.duties.map((d,i) => <p key={i}>{d.section} · {d.label} · {words(d.status)}</p>)}
    </section></Card>}
    <Card><p>{acknowledged ? "You have acknowledged this version." : data.changed_since_acknowledged ? "The itinerary changed since your acknowledgment." : "This version has not been acknowledged."}</p>
      {!acknowledged && <button type="button" className="btn-primary" onClick={() => write("post", "/itinerary/acknowledge",
        { version: data.itinerary_version }, "Itinerary acknowledged.", false)}>Acknowledge itinerary</button>}
    </Card>
    {personal && <Card><h2 className="font-display text-xl">Location consent</h2>
      <p>Location consent · {location.consented ? "Given" : "Not given"}</p><p>{location.note}</p>
    </Card>}
  </>;
}
