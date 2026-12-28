import { CATEGORY_LABEL, dayLabel } from "./providerVisits";
import { money } from "./api";

// FF-46-R006: words for the plan view core/provider_service_plans.py `view` returns (founder A25 with QR-103, QR-104
// and QR-106, on core/agreement_lifecycle.py). Every actor is a side ("provider" or "owner"), never a person. Dates
// are the server's days (UTC), shown with dayLabel so a date never moves a day west of UTC.
export const PROVIDER_LIST = "/service-provider/service-plans";
export const OWNER_LIST = "/me/service-plans";
export const SETTINGS = "/service-provider/service-plans/settings";
export const planRoute = (planId) => `/service-plans/${encodeURIComponent(planId)}`;
// The pages: the server's notices link to the two lists (core/provider_service_plans.py _tell_other_side).
// An answer that says nothing about whether a write landed: none at all, the server's own failure, a timeout (408), a
// rate limit (429), or a sign-in that lapsed (401: the earlier send may have landed before it). A write sent again after
// one of these goes with the same operation_id, so the server returns what was made rather than making it twice.
export const uncertain = (err) => {
  const status = err?.response?.status;
  return !err?.response || status >= 500 || [401, 408, 429].includes(status);
};

export const pagePath = (side, planId) => `${side === "provider" ? PROVIDER_LIST : OWNER_LIST}${planId ? `/${encodeURIComponent(planId)}` : ""}`;

export const CATEGORIES = ["vet", "farrier", "body_worker", "rehab", "other"];   // core/provider_service_plans.CATEGORIES
export const CADENCES = ["weekly", "every_2_weeks", "every_4_weeks", "monthly", "every_6_weeks", "every_8_weeks", "quarterly"];
export const CADENCE_LABEL = {
  weekly: "Every week", every_2_weeks: "Every 2 weeks", every_4_weeks: "Every 4 weeks", monthly: "Every month",
  every_6_weeks: "Every 6 weeks", every_8_weeks: "Every 8 weeks", quarterly: "Every 3 months",
};
export const CHARGES = ["continue", "paused", "reduced"];
export const CHARGES_LABEL = { continue: "Charges continue as usual", paused: "No charges while paused", reduced: "A reduced charge" };
export const VISITS = ["skipped", "made_up_later", "held_slot"];
export const VISITS_LABEL = { skipped: "Visits are skipped", made_up_later: "Missed visits are made up later", held_slot: "The visit slot is held" };

export const categoryLabel = (value) => CATEGORY_LABEL[value] || "Other";
export const cadenceLabel = (value) => CADENCE_LABEL[value] || String(value || "").replace(/_/g, " ");
export const cents = (value) => (Number.isInteger(value) ? money(value / 100) : "—");
export const day = (value) => (value ? dayLabel(value) : "—");
export const priceLine = (terms) => `${cents(terms?.price_cents)} · ${cadenceLabel(terms?.cadence).toLowerCase()}`;

// A plan's state on the server's day (agreement_lifecycle.state_on), as a pill. The pill's words always say the state:
// its dot is under 3:1, so the tone never carries meaning alone.
export const STATE = {
  offered: ["warning", "Offered"],
  not_agreed: ["neutral", "Not Agreed"],
  not_started: ["info", "Not Started"],
  active: ["success", "Active"],
  ending_soon: ["warning", "Ending Soon"],
  continuation_scheduled: ["info", "Continues Monthly"],
  continuing: ["success", "Month to Month"],
  paused: ["warning", "Paused"],
  ended: ["neutral", "Ended"],
};

export const accepted = (plan) => (plan?.versions || []).filter((v) => v.status === "accepted");
export const latestAccepted = (plan) => accepted(plan).reduce((best, v) => (!best || v.number > best.number ? v : best), null);
export const governing = (plan) => (plan?.versions || []).find((v) => v.number === plan?.status?.version) || null;
// Only one version is open at a time (agreement_lifecycle.propose); status names it while its date is still to come
// (pending_version) or once that date has passed undecided (expired_proposal).
export const pendingVersion = (plan) => (plan?.versions || []).find((v) => v.status === "proposed") || null;
export const pendingPause = (plan) => (plan?.pauses || []).find((p) => p.status === "proposed") || null;
// The end decision in force on the governing version (a withdrawn one ends nothing).
export const standingEnd = (plan) => (plan?.end_decisions || []).find((d) => d.choice === "end_on_agreed_date"
  && d.version === plan?.status?.version && d.status !== "withdrawn") || null;

// This screen's words for a plan with nothing agreed: "offered" while its first version waits, "not_agreed" once that
// offer was declined or withdrawn (the server reads both as not_started: nothing governs).
export const stateKey = (plan) => {
  const state = plan?.status?.state;
  if (state === "not_started" && !accepted(plan).length) return pendingVersion(plan) ? "offered" : "not_agreed";
  return STATE[state] ? state : "active";
};

// The terms that describe the plan now: the governing version, else the one agreed to start, else the offer.
export const shownVersion = (plan) => governing(plan) || latestAccepted(plan) || pendingVersion(plan) || (plan?.versions || [])[0] || null;

// Whether the other side is waiting on this reader: a proposal or a pause from the other side, still open.
export const waitsOn = (plan, side) => {
  if (plan?.status?.state === "ended") return false;
  const version = pendingVersion(plan);
  const pause = pendingPause(plan);
  return Boolean((version && version.proposed_side !== side && version.effective_from >= plan.status.on)
    || (pause && pause.proposed_side !== side && pause.starts_on >= plan.status.on));
};

// What one line of a comparison says (agreement_lifecycle.compare `changed`): the terms, then the term's end and its
// month-to-month continuation.
export const CHANGE_LABEL = {
  service: "Service", category: "Category", price_cents: "Price", cadence: "How often", description: "Description",
  ends_on: "Term ends", continuation: "After the term", continuation_terms: "Month-to-month terms",
};
export const changeValue = (key, value) => {
  if (value === null || value === undefined || value === "") {
    return { ends_on: "No end date", continuation: "Ends", continuation_terms: "None" }[key] || "None";
  }
  if (key === "price_cents") return cents(value);
  if (key === "cadence") return cadenceLabel(value);
  if (key === "category") return categoryLabel(value);
  if (key === "ends_on") return day(value);
  if (key === "continuation") return value === "month_to_month" ? "Continues month to month" : String(value);
  if (key === "continuation_terms") return continuationWords(value);
  return String(value);
};
export const continuationWords = (terms) => {
  if (!terms) return "None";
  const notice = Number.isInteger(terms.notice_days) ? `, ${terms.notice_days} days' notice to end` : "";
  return `${cents(terms.price_cents)} a month${notice}`;
};

// Dollars typed by a person to whole cents, or null when it isn't an amount ("90", "90.5", "1,250.00").
export const toCents = (text) => {
  const clean = String(text ?? "").trim().replace(/[$,\s]/g, "");
  if (!/^\d{1,7}(\.\d{1,2})?$/.test(clean)) return null;
  const [whole, part = ""] = clean.split(".");
  return Number(whole) * 100 + Number(part.padEnd(2, "0"));
};
export const toDollars = (value) => (Number.isInteger(value) ? (value / 100).toFixed(2) : "");

// The server's day is UTC's (agreement_lifecycle._today): a plan read carries it as status.on; before any read, this.
export const utcToday = () => new Date().toISOString().slice(0, 10);
export const plusDays = (iso, n) => {
  const [y, m, d] = String(iso).split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
};
export const daysBetween = (from, to) => {
  const [a, b] = [from, to].map((iso) => { const [y, m, d] = String(iso).split("-").map(Number); return Date.UTC(y, m - 1, d); });
  return Math.round((b - a) / 86400000);
};

// The version in force on a day (agreement_lifecycle.governing_version): of the accepted versions whose date has come,
// the one agreed last.
export const governingOn = (plan, on) => accepted(plan).filter((v) => v.effective_from <= on)
  .reduce((best, v) => (!best || v.number > best.number ? v : best), null);
// A version's end, moved by the days its agreed pauses (accepted or returned) added (agreement_lifecycle.effective_end).
export const effectiveEnd = (plan, version) => {
  if (!version?.ends_on) return null;
  const added = (plan?.pauses || [])
    .filter((p) => ["accepted", "returned"].includes(p.status) && p.version === version.number)
    .reduce((sum, p) => sum + (Number(p.end_date_effect_days) || 0), 0);
  return plusDays(version.ends_on, added);
};
// The price invoices charge on a day (core/provider_service_plans._price_on), which a pause's reduced charge must be
// lower than: the continuation's price once past the end with month-to-month, else the term's. Null when nothing
// governs that day.
export const priceOn = (plan, on) => {
  const version = governingOn(plan, on);
  if (!version) return null;
  const end = effectiveEnd(plan, version);
  const continuing = Boolean(end) && on > end && version.continuation === "month_to_month";
  const price = continuing ? version.continuation_terms?.price_cents : version.terms?.price_cents;
  return Number.isInteger(price) ? price : null;
};
