import React from "react";
import { CADENCES, CATEGORIES, cadenceLabel, categoryLabel, toCents, toDollars } from "../../lib/servicePlans";

// FF-46-R006: the terms a plan version carries (core/provider_service_plans.TERMS_FIELDS and SUBJECT): service,
// category, price per visit period in cents and how often, an optional description, its dates, and an optional
// month-to-month continuation after a fixed term that discloses its own price and the notice to end it (QR-104:
// nothing continues by default). Used by the offer form and by a proposed change or renewal.
export const EMPTY_TERMS = {
  service: "", category: "farrier", price: "", cadence: "every_6_weeks", description: "",
  effective_from: "", ends_on: "", continues: false, continuation_price: "", notice_days: "30",
};

// A version's fields as the form holds them (a renewal or change starts from what is agreed).
export const termsForm = (version, over = {}) => ({
  ...EMPTY_TERMS,
  service: version?.terms?.service || "",
  category: version?.terms?.category || EMPTY_TERMS.category,
  price: toDollars(version?.terms?.price_cents),
  cadence: version?.terms?.cadence || EMPTY_TERMS.cadence,
  description: version?.terms?.description || "",
  effective_from: version?.effective_from || "",
  ends_on: version?.ends_on || "",
  continues: version?.continuation === "month_to_month",
  continuation_price: toDollars(version?.continuation_terms?.price_cents),
  notice_days: Number.isInteger(version?.continuation_terms?.notice_days) ? String(version.continuation_terms.notice_days) : EMPTY_TERMS.notice_days,
  ...over,
});

const wholeDays = (text) => (/^\d{1,3}$/.test(String(text).trim()) ? Number(text) : null);

// What is wrong with the form before anything is sent, in a sentence, or null. The server checks everything again.
export const termsProblem = (form) => {
  if (!form.service.trim()) return "Name the service.";
  if (form.service.trim().length > 200) return "Keep the service name to 200 characters.";
  if (toCents(form.price) === null) return "Enter the price in dollars, for example 90 or 90.00.";
  if (!form.effective_from) return "Choose the date the plan starts.";
  if (form.description.length > 1000) return "Keep the description to 1000 characters.";
  if (form.continues) {
    if (!form.ends_on) return "A plan continues month to month only after a fixed term: choose the date the term ends.";
    if (toCents(form.continuation_price) === null) return "Enter the month-to-month price in dollars.";
    const notice = wholeDays(form.notice_days);
    if (notice === null || notice > 366) return "Enter the notice to end it as a whole number of days, up to 366.";
  }
  return null;
};

export const termsBody = (form) => ({
  terms: {
    service: form.service.trim(), category: form.category, price_cents: toCents(form.price), cadence: form.cadence,
    ...(form.description.trim() ? { description: form.description.trim() } : {}),
  },
  effective_from: form.effective_from,
  ends_on: form.ends_on || null,
  continuation: form.continues ? "month_to_month" : null,
  continuation_terms: form.continues ? { price_cents: toCents(form.continuation_price), notice_days: wholeDays(form.notice_days) } : null,
});

export default function PlanTermsFields({ form, setForm, idPrefix, minDate, lockCategory = false, lockPrice = null, lockTerms = false }) {
  const set = (key) => (event) => {
    const value = event.target.type === "checkbox" ? event.target.checked : event.target.value;
    setForm((now) => ({ ...now, [key]: value }));
  };
  const id = (key) => `${idPrefix}-${key}`;
  const field = "input w-full min-h-[44px]";
  return (
    <div className="space-y-4">
      <div className="grid sm:grid-cols-2 gap-4">
        <div>
          <label htmlFor={id("service")} className="block text-sm text-equine-ink mb-1">Service</label>
          <input id={id("service")} className={field} value={form.service} onChange={set("service")} maxLength={200}
            disabled={lockTerms} placeholder="For example: Trim and balance" data-testid={id("service")} />
        </div>
        <div>
          <label htmlFor={id("category")} className="block text-sm text-equine-ink mb-1">Category</label>
          <select id={id("category")} className={field} value={form.category} onChange={set("category")} disabled={lockCategory || lockTerms} data-testid={id("category")}>
            {CATEGORIES.map((value) => <option key={value} value={value}>{categoryLabel(value)}</option>)}
          </select>
          {lockCategory && <p className="text-xs text-equine-inkMuted mt-1">A plan keeps its category. Offer a new plan for another kind of service.</p>}
        </div>
        <div>
          <label htmlFor={id("price")} className="block text-sm text-equine-ink mb-1">Price each time ($)</label>
          <input id={id("price")} className={field} inputMode="decimal" value={form.price} onChange={set("price")}
            disabled={Boolean(lockPrice) || lockTerms} data-testid={id("price")} />
          {lockPrice && <p className="text-xs text-equine-inkMuted mt-1">{lockPrice}</p>}
        </div>
        <div>
          <label htmlFor={id("cadence")} className="block text-sm text-equine-ink mb-1">How often</label>
          <select id={id("cadence")} className={field} value={form.cadence} onChange={set("cadence")} disabled={lockTerms} data-testid={id("cadence")}>
            {CADENCES.map((value) => <option key={value} value={value}>{cadenceLabel(value)}</option>)}
          </select>
        </div>
      </div>
      <div>
        <label htmlFor={id("description")} className="block text-sm text-equine-ink mb-1">Description (optional)</label>
        <textarea id={id("description")} className={`${field} min-h-[88px]`} value={form.description} onChange={set("description")}
          maxLength={1000} disabled={lockTerms} data-testid={id("description")} />
      </div>
      <div className="grid sm:grid-cols-2 gap-4">
        <div>
          <label htmlFor={id("effective_from")} className="block text-sm text-equine-ink mb-1">Starts</label>
          <input id={id("effective_from")} type="date" className={field} value={form.effective_from} min={minDate || undefined}
            onChange={set("effective_from")} data-testid={id("effective_from")} />
        </div>
        <div>
          <label htmlFor={id("ends_on")} className="block text-sm text-equine-ink mb-1">Term ends (optional)</label>
          <input id={id("ends_on")} type="date" className={field} value={form.ends_on} onChange={set("ends_on")} data-testid={id("ends_on")} />
          <p className="text-xs text-equine-inkMuted mt-1">Leave empty for a plan with no end date.</p>
        </div>
      </div>
      <fieldset className="space-y-3">
        <legend className="text-sm text-equine-ink">After the term</legend>
        <label className="flex items-start gap-3 min-h-[44px]">
          <input type="checkbox" className="mt-1" checked={form.continues} onChange={set("continues")} disabled={lockTerms} data-testid={id("continues")} />
          <span className="text-sm text-equine-ink">Continue month to month after the term ends, at the price and notice below, until either side ends it.</span>
        </label>
        {form.continues && (
          <div className="grid sm:grid-cols-2 gap-4">
            <div>
              <label htmlFor={id("continuation_price")} className="block text-sm text-equine-ink mb-1">Price each month ($)</label>
              <input id={id("continuation_price")} className={field} inputMode="decimal" value={form.continuation_price}
                onChange={set("continuation_price")} disabled={lockTerms} data-testid={id("continuation_price")} />
            </div>
            <div>
              <label htmlFor={id("notice_days")} className="block text-sm text-equine-ink mb-1">Notice to end (days)</label>
              <input id={id("notice_days")} className={field} inputMode="numeric" value={form.notice_days}
                onChange={set("notice_days")} disabled={lockTerms} data-testid={id("notice_days")} />
            </div>
          </div>
        )}
      </fieldset>
    </div>
  );
}
