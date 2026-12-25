// FF-06-R003 (Q8, ruled 24 Dec): a history entry opens where its page shows that record to this reader, and nowhere
// else: never a link that lands on a refusal or on a panel that isn't there. A task of another kind opens nothing
// (no page shows a single task). Each page says what it shows; these say where each kind of entry opens.

const kindOf = (ev) => (typeof ev?.event_type === "string" ? ev.event_type : "");
const isLifeEvent = (ev) => kindOf(ev).startsWith("life_fact.");

// The horse page (staff): the tab for its kind, the life events above the tabs, or the Identity tab for management.
export const STAFF_RECORD_TABS = { vet: "health", medication: "medications", feed: "feed" };
export const STAFF_IDENTITY_KINDS = /^horse\.(correction_|identity_request_|passport_recorded$|merge_|transfer_completed$)/;

export function staffRecordLink(ev, { horseId, lifeShown = false, manages = false } = {}) {
  if (!horseId) return null;
  const base = `/horses/${encodeURIComponent(horseId)}`;
  if (isLifeEvent(ev)) return lifeShown ? `${base}?tab=timeline#life-events` : null;
  if (ev?.category === "identity") return manages && STAFF_IDENTITY_KINDS.test(kindOf(ev)) ? `${base}?tab=identity` : null;
  const slug = STAFF_RECORD_TABS[ev?.category];
  return slug ? `${base}?tab=${slug}` : null;
}

// The owner page: a vet entry the Health section's veterinary records, a life event the life events panel, an identity
// or passport entry the passport. A merge or a transfer opens nothing here.
export const OWNER_PASSPORT_KINDS = /^horse\.(correction_|identity_request_|passport_recorded$)/;

export function ownerRecordLink(ev, { here, lifeShown = false, passportShown = false, vetShown = false } = {}) {
  if (typeof here !== "string" || !here) return null;
  if (isLifeEvent(ev)) return lifeShown ? `${here}#life-events` : null;
  if (ev?.category === "identity") return passportShown && OWNER_PASSPORT_KINDS.test(kindOf(ev)) ? `${here}#passport` : null;
  return ev?.category === "vet" && vetShown ? `${here}#care-health` : null;
}
