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
    <p>{budget ? "Spending limit · " + eventMoney(budget.max_cents) : "No spending limit is set."}</p>
    <p>If {name} is a child, every guardian who can sign {name} up for events shares this one limit and can see and change it. {name} does not see it.</p>
    {budget?.share_with_trainer && <p>If you share it, trainers and managers at this barn, barn administrators, and people given training-management access here can see it.</p>}
    {editing === riderId ? <LimitForm {...{ riderId, budget, version, write }} close={() => setEditing(null)} />
      : <button type="button" className="btn-secondary" disabled={editing !== null} onClick={() => setEditing(riderId)}>
        Edit limit for {name}</button>}
  </section>;
}
