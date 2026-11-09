import { barnTime } from "./barnTime";

// FF-14-R006 (founder, 31 Oct 2026): a trainer decides whether a package's lesson
// credits expire, and what happens at expiry: forfeit (the default) or a refund as
// account credit or cash, which waits for the trainer's confirmation. The API stores
// the terms on the package and copies them onto each purchase (core/package_terms.py);
// these helpers only put them in words.

export const MAX_EXPIRY_DAYS = 1095;
export const REFUND_FORMS = ["account_credit", "cash"];

const AFTER = {
  forfeit: "Unused credits are then forfeit.",
  account_credit: "Unused credits are then refunded as account credit, once the trainer confirms.",
  cash: "Unused credits are then refunded as cash, once the trainer confirms.",
};

// The terms in one or two sentences; null when the credits never expire.
export function describeTerms(terms) {
  if (!terms || !terms.expires) return null;
  const days = terms.expires_after_days;
  const when = Number.isSafeInteger(days) && days > 0
    ? `Credits expire ${days} day${days === 1 ? "" : "s"} after they are issued.` : "Credits expire.";
  const after = terms.at_expiry === "refund" ? AFTER[terms.refund_form]
    : terms.at_expiry == null || terms.at_expiry === "forfeit" ? AFTER.forfeit : null;
  return after ? `${when} ${after}` : when;
}

const REVIEW = { expired: true, review: true, text: "Expiry needs review. These credits cover no lessons until it is fixed." };
// No credits to describe: the checkout failed, was abandoned, or was refunded.
const CLOSED = new Set(["void", "failed", "refunded", "cancelled"]);

// An instant the server would also read: ISO with a time zone (core/package_terms._instant).
function instant(value) {
  if (typeof value !== "string" || !/(Z|[+-]\d{2}:?\d{2})$/i.test(value.trim())) return null;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export function shownInstant(date, zone) {
  return zone ? barnTime(date, zone) : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// A purchase's expiry in words, from the snapshotted terms and credit_expires_at,
// or a My lessons allowance row's expires_at / expired. Null when nothing expires.
export function purchaseExpiry(row, now = new Date(), zone) {
  if (!row || CLOSED.has(row.status)) return null;
  const terms = row.credit_expiry;
  if (terms && !terms.expires) return null;
  if (row.credit_expiry_unreadable) return REVIEW;
  const raw = row.credit_expires_at ?? row.expires_at ?? null;
  if (raw == null) {
    if (row.expired === true) return REVIEW;  // the server says these credits cover nothing
    if (!terms) return null;
    // Credits not issued yet (a payment still settling): the clock starts when they are.
    return row.activated_at ? REVIEW : { expired: false, text: describeTerms(terms) };
  }
  const at = instant(raw);
  if (!at) return REVIEW;
  const expired = typeof row.expired === "boolean" ? row.expired : at.getTime() <= now.getTime();
  return expired
    ? { expired: true, text: `Expired ${shownInstant(at, zone)}. These credits cover only lessons that started before then.` }
    : { expired: false, text: `These credits cover lessons that start before ${shownInstant(at, zone)}.` };
}

// The expiry terms the package form sends: { terms }, { error }, or null for none.
// While the API does not offer expiring credits, a ticked box (say, from a restored
// draft) is refused rather than silently published as credits that never expire.
export function expiryToSend(form, options) {
  if (!form.expires) return null;
  if (!options) return { error: "Expiring credits are not available right now. Untick \"Lesson credits expire\" or try again later." };
  const max = Number.isSafeInteger(options.max_days) ? options.max_days : MAX_EXPIRY_DAYS;
  const forms = Array.isArray(options.refund_forms) ? options.refund_forms : REFUND_FORMS;
  const days = Number(form.expires_after_days);
  if (!Number.isSafeInteger(days) || days < 1 || days > max) return { error: `Credits expire after 1 to ${max} days` };
  const refund = form.at_expiry === "refund";
  if (refund && !forms.includes(form.refund_form)) return { error: "Choose how unused credits are refunded: account credit or cash" };
  return { terms: { expires: true, expires_after_days: days, at_expiry: refund ? "refund" : "forfeit", refund_form: refund ? form.refund_form : null } };
}
