import React, { useState } from "react";
import { dollarHelp, eventCents, eventDollars, eventMoney } from "../lib/eventMoney";

function LimitForm({ riderId, budget, version, write, close }) {
  const [originalVersion] = useState(version);
  const [amount, setAmount] = useState(budget ? eventDollars(budget.max_cents) : "");
  const [stopSharing, setStopSharing] = useState(false);
  const [error, setError] = useState("");
  async function save(maximum) {
    const share = maximum !== null && budget?.share_with_trainer === true && !stopSharing;
    if (await write("put", "/budget", { rider_id: riderId, version: originalVersion, max_cents: maximum, share_with_trainer: share },
      maximum === null ? "Family limit removed." : "Family limit saved.")) close();
  }
  function submit(e) {
    e.preventDefault();
    const cents = eventCents(amount);
    if (cents === null) { setError(dollarHelp); return; }
    save(cents);
  }
  return <form onSubmit={submit} className="space-y-2">
    <label>Family limit in dollars<input type="text" inputMode="decimal" required value={amount}
      onChange={e => { setAmount(e.target.value); setError(""); }} /></label>
    {budget?.share_with_trainer && <label><input type="checkbox" checked={stopSharing} onChange={e => setStopSharing(e.target.checked)} /> Stop sharing with staff</label>}
    {error && <p role="alert">{error}</p>}
    <div className="flex gap-3 flex-wrap">
      <button type="submit" className="btn-primary">Save limit</button>
      {budget && <button type="button" className="btn-secondary" onClick={() => save(null)}>Remove limit</button>}
      <button type="button" onClick={close}>Cancel edit</button>
    </div>
  </form>;
}

export default function EventFamilyLimit({ riderId, name, budget, version, editing, setEditing, write }) {
  return <section className="mt-4 space-y-2">
    <p>{budget ? "Family limit · " + eventMoney(budget.max_cents) : "No family limit is set."}</p>
    <p>For a child’s limit</p>
    <p>This limit is shared by {name}'s family. Any guardian of {name} can see it and change it.</p>
    {budget?.share_with_trainer && <p>This limit is currently shared with staff who have training-management access at this barn.</p>}
    {editing === riderId ? <LimitForm {...{ riderId, budget, version, write }} close={() => setEditing(null)} />
      : <button type="button" className="btn-secondary" disabled={editing !== null} onClick={() => setEditing(riderId)}>
        Edit limit for {name}</button>}
  </section>;
}
