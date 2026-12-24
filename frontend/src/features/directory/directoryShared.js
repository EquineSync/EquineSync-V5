// The provider directory (FF-27-R001, R003, R004, R005, R011), routes/provider_directory.py. Every route answers
// 404 {"detail": "Not found"} while PROVIDER_FEATURES omits `directory`, and the three review routes also need
// `directory_reviews`; so each screen stays away until its own route has answered once.
export const OWN_LISTING = "/service-provider/directory/listing";
export const SEARCH = "/directory/providers";
export const MY_REVIEWS = "/directory/reviews/mine";
export const ADMIN = "/admin/provider-directory";

// core/provider_directory.py CATEGORY_BY_ROLE: fixed from the provider's role when the listing is first saved.
export const CATEGORY_LABEL = { vet: "Vet", farrier: "Farrier", other: "Other provider" };
export const CATEGORIES = ["vet", "farrier", "other"];

// Listing state (core: unlisted | listed | withdrawn | restricted). Search shows only `listed`.
export const LISTING_STATE = {
  unlisted: ["neutral", "Not in search"],
  listed: ["success", "In search"],
  withdrawn: ["neutral", "Withdrawn from search"],
  restricted: ["critical", "Restricted: hidden from search"],
};
// Version status (core: draft | submitted | published | rejected | superseded | withdrawn).
export const VERSION_STATUS = {
  draft: ["neutral", "Private draft"],
  submitted: ["warning", "Waiting for review"],
  published: ["success", "Published"],
  rejected: ["critical", "Not published"],
  superseded: ["neutral", "Replaced by a later version"],
  withdrawn: ["neutral", "Withdrawn"],
};
// Review status (FF-27-R005, core: held | published | rejected): each review is held until a platform admin publishes or
// rejects it. A review from before then may still read superseded beside held.
export const REVIEW_STATUS = {
  held: ["neutral", "Waiting to be published"],
  published: ["success", "Published"],
  rejected: ["critical", "Not published"],
};
// FF-27-R011: an appeal as its sender sees it (core _appellant_view: waiting | upheld | overturned, and closed for a
// restriction lifted another way before its appeal was decided). Upheld keeps the first decision; overturned changes it.
export const APPEAL_STATUS = {
  waiting: ["warning", "Waiting for a decision"],
  upheld: ["neutral", "First decision kept"],
  overturned: ["success", "First decision changed"],
  closed: ["neutral", "Closed"],
};
export const APPEAL_WORDS = {
  restriction: {
    waiting: "A platform admin who didn't restrict your listing decides your appeal. Their decision and its reason show here.",
    upheld: "Your listing stays restricted.",
    overturned: "The restriction was lifted.",
    closed: "The restriction was lifted before your appeal was decided, so there was nothing left to decide.",
  },
  review: {
    waiting: "A platform admin who didn't make the first decision decides your appeal. Their decision and its reason show here.",
    upheld: "Your review stays unpublished.",
    overturned: "Your review is published on the listing.",
  },
};
export const APPEAL_RULES = {
  restriction: "You can appeal this restriction once, in writing. A platform admin who didn't restrict your listing decides it. A version that wasn't published isn't appealed: change your draft and send it again.",
  review: "You can appeal this decision once, in writing. A platform admin who didn't make it decides your appeal.",
};
export const APPEALS_OF = (reviewId) => `/directory/reviews/${encodeURIComponent(reviewId)}/appeal`;

// Why the server let a review be sent (core review_basis), for the admins who decide it.
export const REVIEW_BASIS = { completed_visit: "after a completed visit", paid_invoice: "after a paid invoice" };

// A published review's month as words: "2026-12" reads "December 2026"; anything else is left out.
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
  "November", "December"];
export const monthWords = (month) => {
  const match = typeof month === "string" ? /^(\d{4})-(\d{2})$/.exec(month) : null;
  const index = match ? Number(match[2]) - 1 : -1;
  return index >= 0 && index < 12 ? `${MONTHS[index]} ${match[1]}` : null;
};

// The allowlisted listing fields (core _fields: TEXT_FIELDS and LIST_FIELDS), in the order they are shown.
export const FIELDS = [
  { name: "display_name", label: "Display name", limit: 120 },
  { name: "bio", label: "About", limit: 1000, long: true },
  { name: "services", label: "Services", list: true, most: 10 },
  { name: "service_area_states", label: "Service area (states)", list: true, most: 60 },
  { name: "phone", label: "Phone", limit: 40 },
  { name: "email", label: "Email", limit: 200 },
  { name: "website", label: "Website", limit: 300 },
];
export const FIELD_LABEL = Object.fromEntries(FIELDS.map((field) => [field.name, field.label]));

export const labelOf = (map, key) => map[key] || ["neutral", key ? String(key).replace(/_/g, " ") : "Unknown"];

// The server's own words when it gave any: a string detail, FastAPI's list-shaped 422 detail, or a {code, message}
// object. Never a transport message.
export const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const words = detail.map((item) => (typeof item?.msg === "string" ? item.msg : null)).filter(Boolean).join(" ");
    if (words) return words;
  }
  if (detail && typeof detail === "object" && typeof detail.message === "string" && detail.message.trim()) return detail.message;
  return fallback;
};

// The switch's own answer: the route's 404 {"detail": "Not found"} (FastAPI's unknown-route 404 says "Not Found").
export const switchedOff = (error) => error?.response?.status === 404
  && ["Not found", "Not Found"].includes(error?.response?.data?.detail);

// One identity for keying a screen: useOperationalContext (hooks/useOperationalRecovery.js) seals a screen for good once
// the person, barn or role differs from the first one it saw, so each screen remounts, and reads afresh, on a change.
export const identityKey = (user, barn) => JSON.stringify([
  user?.id, barn || user?.barn_id || user?.primary_barn_id || null, user?.role, user?.platform_role,
]);

// A search result holds only the fields its provider made public (core/provider_directory.py public_view), so a
// missing one was not shared in search: it is never shown as blank.
export const sharedWords = (value) => {
  if (Array.isArray(value)) return value.length ? value.join(", ") : "Not shared";
  if (typeof value === "string" && value.trim()) return value;
  return "Not shared";
};

// A listed value as words: a list is joined, a missing value is "Unknown", never blank.
export const valueWords = (value) => {
  if (Array.isArray(value)) return value.length ? value.join(", ") : "Unknown";
  if (typeof value === "string" && value.trim()) return value;
  return "Unknown";
};
