import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { amountMatcher } from "../lib/doseOutcomes";
import { Card } from "./Primitives";

// Founder C54 (3 Nov 2026): a medication order is quick to enter (medicine, dose, how often, route, times) and nothing
// is filled in for the person: route and times stay empty unless typed. Offered only where the server says this person
// may enter an order for this horse (GET /care/order-entry, decided as the write decides it; 404 while
// CARE_ORDER_QUICK_ENTRY_ENABLED is off, and then nothing shows). Who may give the medicine comes with C56.
export const ORDER_ENTRY = "/care/order-entry";

const FIELD = "mt-1 w-full bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink";

function OrderForm({ horseId, answer, requestConfig, onCreated, onClose }) {
  const [name, setName] = useState("");
  const [dosage, setDosage] = useState("");
  const [frequency, setFrequency] = useState("");
  const [route, setRoute] = useState("");
  const [times, setTimes] = useState([]);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(null);
  const [touched, setTouched] = useState(false);   // what is missing is said once the person has started, not on open
  const matcher = amountMatcher(answer.dosage_pattern);
  const problem = !name.trim() ? "Enter the medicine."
    : !matcher.test(dosage) ? "Enter the dose as a number with a unit (for example 1 g)."
    : !frequency.trim() ? "Say how often it is given."
    : times.some((t) => !t) ? "Enter each time, or remove it."
    : null;
  const save = async (event) => {
    event.preventDefault();
    if (busy || problem) return;
    setBusy(true);
    setRefused(null);
    try {
      const made = await api.post("/medications", {
        horse_id: horseId, name: name.trim(), dosage: dosage.trim(), frequency: frequency.trim(),
        route: route.trim() || null, times,
      }, requestConfig);
      onCreated(made.data);
    } catch (e) {
      const detail = e?.response?.data?.detail;
      setRefused(typeof detail === "string" ? detail : "This order was not saved. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  };
  const setTime = (i, value) => setTimes((all) => all.map((t, j) => (j === i ? value : t)));
  return (
    <form onSubmit={save} onChange={() => { setTouched(true); setRefused(null); }} className="space-y-2" data-testid="med-order-form">
      <label className="block text-[12px] text-equine-ink">Medicine
        <input value={name} maxLength={120} disabled={busy} onChange={(e) => setName(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-[12px] text-equine-ink">Dose
        <input value={dosage} maxLength={40} disabled={busy} onChange={(e) => setDosage(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-[12px] text-equine-ink">How often
        <input value={frequency} maxLength={120} disabled={busy} onChange={(e) => setFrequency(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-[12px] text-equine-ink">Route (optional)
        <input value={route} maxLength={60} disabled={busy} onChange={(e) => setRoute(e.target.value)} className={FIELD} />
      </label>
      <fieldset className="space-y-1.5">
        <legend className="text-[12px] text-equine-ink">Times (optional)</legend>
        {times.map((t, i) => (   // a time's place in the list is its identity: nothing else names it
          <div key={i} className="flex gap-2 items-center">
            <input type="time" aria-label={`Time ${i + 1}`} value={t} disabled={busy} onChange={(e) => setTime(i, e.target.value)}
              className="bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink" />
            <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy}
              onClick={() => { setTouched(true); setTimes((all) => all.filter((_, j) => j !== i)); }}>Remove</button>
          </div>
        ))}
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy}
          onClick={() => { setTouched(true); setTimes((all) => [...all, ""]); }}>Add a time</button>
      </fieldset>
      {/* Always in the page, so a screen reader announces each change of what is missing. */}
      <p role="status" className="text-[12px] text-equine-clay">{touched && problem ? problem : ""}</p>
      {refused && <p role="alert" className="text-[12px] text-equine-clay">{refused}</p>}
      <div className="flex gap-2">
        <button className="btn-primary text-[12px] !py-1.5 !px-3 min-h-11 disabled:opacity-50" disabled={busy || Boolean(problem)}>
          Save order
        </button>
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy} onClick={onClose}>Cancel</button>
      </div>
    </form>
  );
}

export default function MedicationOrderEntry({ horseId, requestConfig, onCreated }) {
  const [answer, setAnswer] = useState(null);
  const [open, setOpen] = useState(false);
  const [saved, setSaved] = useState(null);
  useEffect(() => {
    let live = true;
    setAnswer(null);
    api.get(ORDER_ENTRY, { ...requestConfig, params: { horse_id: horseId } })
      .then((r) => { if (live) setAnswer(r?.data || null); })
      .catch(() => { if (live) setAnswer(null); });   // off (404), refused or unreachable: the form is not offered
    return () => { live = false; };
  }, [horseId, requestConfig]);
  if (!answer?.can_order) return null;
  const created = (order) => {
    setOpen(false);
    setSaved(order?.name || "The order");
    onCreated(order);
  };
  return (
    <Card className="mb-4" data-testid="med-order-entry">
      {open ? (
        <OrderForm horseId={horseId} answer={answer} requestConfig={requestConfig} onCreated={created}
          onClose={() => setOpen(false)} />
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className="btn-primary text-[12px] !py-1.5 !px-3 min-h-11"
            onClick={() => { setSaved(null); setOpen(true); }}>New medication order</button>
          {saved && <p role="status" className="text-[12px] text-equine-inkMuted">{saved} saved as an order.</p>}
        </div>
      )}
    </Card>
  );
}
