import React from "react";
import { CHARGES, CHARGES_LABEL, VISITS, VISITS_LABEL, cents, priceOn, toCents } from "../../lib/servicePlans";

// FF-46-R006 (QR-106): an agreed temporary pause states its dates and expected return, what happens to charges (and a
// reduced charge's own price) and to the scheduled visits (core/provider_service_plans.PAUSE_FIELDS). It never freezes
// charges, extends the term or refunds anything by itself: only an agreed number of days added to the term's end moves
// it, and only for a pause inside a fixed term whose end isn't already settled.
export const EMPTY_PAUSE = {
  starts_on: "", expected_return_on: "", charges: "continue", reduced_price: "", visits: "skipped", note: "", end_days: "0",
};

// A reduced charge is lower than the plan's price on the pause's start date, as the server checks it (Q10). With no
// version in force that day the screen leaves the dates to the server, which refuses them.
export const pauseProblem = (form, today, plan) => {
  if (!form.starts_on || !form.expected_return_on) return "Choose when the pause starts and when services are expected back.";
  if (today && form.starts_on < today) return "A pause starts today or later.";
  if (form.expected_return_on <= form.starts_on) return "The expected return is after the pause starts.";
  if (form.charges === "reduced" && toCents(form.reduced_price) === null) return "Enter the reduced charge in dollars.";
  const price = form.charges === "reduced" ? priceOn(plan, form.starts_on) : null;
  if (price !== null && toCents(form.reduced_price) >= price) return `The reduced charge must be lower than ${cents(price)}, the plan's price when the pause starts.`;
  if (form.note.length > 500) return "Keep the note to 500 characters.";
  if (!/^\d{1,3}$/.test(String(form.end_days).trim()) || Number(form.end_days) > 366) return "Enter the days added to the term's end as a whole number, up to 366.";
  return null;
};

export const pauseBody = (form, canMoveEnd) => ({
  starts_on: form.starts_on,
  expected_return_on: form.expected_return_on,
  effects: {
    charges: form.charges, visits: form.visits,
    ...(form.charges === "reduced" ? { reduced_price_cents: toCents(form.reduced_price) } : {}),
    ...(form.note.trim() ? { note: form.note.trim() } : {}),
  },
  end_date_effect_days: canMoveEnd ? Number(form.end_days) : 0,
});

export default function PlanPauseForm({ form, setForm, minDate, canMoveEnd }) {
  const set = (key) => (event) => { const value = event.target.value; setForm((now) => ({ ...now, [key]: value })); };
  const field = "input w-full min-h-[44px]";
  return (
    <div className="space-y-4">
      <div className="grid sm:grid-cols-2 gap-4">
        <div>
          <label htmlFor="pause-starts" className="block text-sm text-equine-ink mb-1">Pause starts</label>
          <input id="pause-starts" type="date" className={field} min={minDate || undefined} value={form.starts_on} onChange={set("starts_on")} data-testid="pause-starts" />
        </div>
        <div>
          <label htmlFor="pause-back" className="block text-sm text-equine-ink mb-1">Expected back</label>
          <input id="pause-back" type="date" className={field} min={form.starts_on || minDate || undefined} value={form.expected_return_on} onChange={set("expected_return_on")} data-testid="pause-back" />
        </div>
      </div>
      <fieldset>
        <legend className="text-sm text-equine-ink mb-2">Charges while paused</legend>
        <div className="space-y-1">
          {CHARGES.map((value) => (
            <label key={value} className="flex items-center gap-3 min-h-[44px] text-sm text-equine-ink">
              <input type="radio" name="pause-charges" value={value} checked={form.charges === value} onChange={set("charges")} data-testid={`pause-charges-${value}`} />
              {CHARGES_LABEL[value]}
            </label>
          ))}
        </div>
        {form.charges === "reduced" && (
          <div className="mt-2 max-w-xs">
            <label htmlFor="pause-reduced" className="block text-sm text-equine-ink mb-1">Reduced charge each time ($)</label>
            <input id="pause-reduced" className={field} inputMode="decimal" value={form.reduced_price} onChange={set("reduced_price")} data-testid="pause-reduced" />
          </div>
        )}
      </fieldset>
      <fieldset>
        <legend className="text-sm text-equine-ink mb-2">Visits while paused</legend>
        <div className="space-y-1">
          {VISITS.map((value) => (
            <label key={value} className="flex items-center gap-3 min-h-[44px] text-sm text-equine-ink">
              <input type="radio" name="pause-visits" value={value} checked={form.visits === value} onChange={set("visits")} data-testid={`pause-visits-${value}`} />
              {VISITS_LABEL[value]}
            </label>
          ))}
        </div>
      </fieldset>
      {canMoveEnd && (
        <div className="max-w-xs">
          <label htmlFor="pause-end-days" className="block text-sm text-equine-ink mb-1">Days added to the term's end</label>
          <input id="pause-end-days" className={field} inputMode="numeric" value={form.end_days} onChange={set("end_days")} data-testid="pause-end-days" />
          <p className="text-sm text-equine-inkMuted mt-1">0 keeps the end date as it is. Only a pause inside the term can move it.</p>
        </div>
      )}
      <div>
        <label htmlFor="pause-note" className="block text-sm text-equine-ink mb-1">Note (optional)</label>
        <textarea id="pause-note" className={`${field} min-h-[72px]`} maxLength={500} value={form.note} onChange={set("note")} data-testid="pause-note" />
      </div>
    </div>
  );
}
