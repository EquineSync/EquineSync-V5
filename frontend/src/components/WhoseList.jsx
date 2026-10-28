import React from "react";

// Founder B7-5: a verified guardian manages a minor's own lists (tack, Recurring orders)
// by naming them as for_user_id; the minor reads their own list.
export const forUser = (whose) => (whose ? [{ params: { for_user_id: whose } }] : []);

export function WhoseList({ caps, whose, setWhose, mine, label }) {
  const minors = caps?.managed_minors || [];
  if (minors.length === 0) return null;
  return (
    <select className="input text-[12.5px] mb-3" value={whose} aria-label={label} onChange={(e) => setWhose(e.target.value)}>
      <option value="">{mine}</option>
      {minors.map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}
    </select>
  );
}
