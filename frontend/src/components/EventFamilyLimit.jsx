import React, { useState } from "react";
import { dollarHelp, eventCents, eventDollars, eventMoney } from "../lib/eventMoney";

const sentence = text => text.charAt(0).toUpperCase() + text.slice(1);

// FF-36-R006 (lead, 9 Dec): a limit can be shared only with the rider's own trainer, and only when the server says the
// rider has one (trainer_linked). A share already made can be kept or stopped; a new one needs a trainer to see it.
function LimitForm({ riderId, name, budget, canShare, version, limitVersion, write, close }) {
  const [originalVersion] = useState(version);
  // FF-17-R006 (issue 1764): the limit's own version, so the trainer's estimate or another family's limit changing in
  // the meantime doesn't refuse this save. An older answer without it still sends the estimate's version.
  const [originalLimit] = useState(limitVersion);
  const [amount, setAmount] = useState(budget ? eventDollars(budget.max_cents) : "");
  const wasShared = budget?.share_with_trainer === true;
  const [share, setShare] = useState(wasShared);
  const [error, setError] = useState("");
  async function save(maximum) {
    const shared = maximum !== null && (canShare || wasShared) && share;
    if (await write("put", "/budget", { rider_id: riderId, version: originalVersion,
      ...(Number.isInteger(originalLimit) && { limit_version: originalLimit }), max_cents: maximum, share_with_trainer: shared },
      maximum === null ? "Spending limit removed." : "Spending limit saved.")) close();
  }
  function submit(e) {
    e.preventDefault();
    const cents = eventCents(amount);
    if (cents === null) { setError(dollarHelp); return; }
    save(cents);
  }
  return <form onSubmit={submit} className="space-y-2">
    <label>Spending limit in dollars<input type="text" inputMode="decimal" required value={amount}
      onChange={e => { setAmount(e.target.value); setError(""); }} /></label>
    {(canShare || wasShared) && <label><input type="checkbox" checked={share} onChange={e => setShare(e.target.checked)} /> Share this limit
      with {name}’s trainer</label>}
    {error && <p role="alert">{error}</p>}
    <div className="flex gap-3 flex-wrap">
      <button type="submit" className="btn-primary">Save limit</button>
      {budget && <button type="button" className="btn-secondary" onClick={() => save(null)}>Remove limit</button>}
      <button type="button" onClick={close}>Cancel edit</button>
    </div>
  </form>;
}

export default function EventFamilyLimit({ riderId, name, budget, canShare, version, limitVersion, adult, editing, setEditing, write }) {
  const shared = budget?.share_with_trainer === true;
  return <section className="mt-4 space-y-2">
    <p>{budget ? "Spending limit · " + eventMoney(budget.max_cents) : "No spending limit is set."}</p>
    {/* A share kept after the trainer left is still the family's choice (lead, 9 Dec), but no trainer sees it now. */}
    {budget && (shared || canShare) && <p>{!shared ? "Not shared with " + name + "’s trainer."
      : canShare ? "Shared with " + name + "’s trainer."
        : "Marked as shared, but " + name + " has no trainer at this barn now, so no trainer sees it."}</p>}
    {adult === true ? <p>Everyone who can agree to {name}’s event costs at this barn shares this one limit and can see and change it.</p>
      : adult === false ? <p>Every guardian who can sign {name} up for events shares this one limit and can see and change it. {sentence(name)} does not see it.</p>
        : <p>If {name} is a child, every guardian who can sign {name} up for events shares this one limit and can see and change it. {sentence(name)} does not see it.</p>}
    {shared || canShare
      ? <p>A shared limit is seen only by {name}’s own trainers at this barn, not by barn managers, administrators or people given training-management access.
        Sharing doesn’t authorise spending or set a cap.</p>
      : <p>{sentence(name)} has no trainer at this barn yet, so this limit can’t be shared.</p>}
    {editing === riderId ? <LimitForm {...{ riderId, name, budget, canShare, version, limitVersion, write }} close={() => setEditing(null)} />
      : <button type="button" className="btn-secondary" disabled={editing !== null} onClick={() => setEditing(riderId)}>
        Edit limit for {name}</button>}
  </section>;
}
