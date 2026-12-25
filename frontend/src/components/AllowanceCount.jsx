import React from "react";

// FF-14-R002, R010 (c): how much of an agreement's allowance is used in its current period, in the same words on My
// Lessons and on the payer's Trainer Agreements page. The server sends no period when it can't count one.
export default function AllowanceCount({ row }) {
  const period = row.current_period;
  return period ? <>
    <p>{period.used_quarters / 4} used · {period.remaining_quarters / 4} remaining of {period.total_quarters / 4} {row.unit}</p>
    <p className="text-sm text-equine-inkMuted">{period.start} through {period.end || "open end"} ({period.zone})</p>
  </> : <p className="text-sm text-equine-inkMuted">This is the included contract allowance. A remaining balance is not calculated here.</p>;
}
