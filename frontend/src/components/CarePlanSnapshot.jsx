import React from "react";

const labels = { grain_feed_type: "Feed", amount_value: "Planned amount", amount_unit: "Unit", schedule: "Schedule",
  time: "Time", label: "Period", amount: "Amount", duration: "Duration", paddock: "Paddock",
  pasture_paddock_assignment: "Pasture or paddock", turnout_group: "Turnout group", required_apparel: "Required gear" };
function Value({ value }) {
  if (value == null || value === "") return <span>Not recorded</span>;
  if (Array.isArray(value)) return value.length ? <ul className="list-disc ml-4">{value.map((v, i) => <li key={i}><Value value={v} /></li>)}</ul> : <span>Not recorded</span>;
  if (typeof value === "object") return <dl>{Object.entries(value).filter(([k]) => labels[k]).map(([key, v]) => <div key={key} className="flex flex-wrap gap-x-2"><dt>{labels[key]}:</dt><dd><Value value={v} /></dd></div>)}</dl>;
  return <span>{typeof value === "boolean" ? value ? "Yes" : "No" : String(value)}</span>;
}
export default function CarePlanSnapshot({ plan }) {
  return <div className="space-y-2 text-sm">
    <div><strong>Planned feeding</strong><Value value={plan?.feeding} /></div>
    {plan?.legacy_feed_plan && <div><strong>Earlier feeding note</strong><p>{plan.legacy_feed_plan}</p></div>}
    <div><strong>Planned turnout</strong><Value value={plan?.turnout} /></div>
    <p>{plan?.profile_updated_at ? `Instructions last recorded: ${new Date(plan.profile_updated_at).toLocaleString()}` : "Instruction date is not recorded. Verify current instructions."}</p>
  </div>;
}
