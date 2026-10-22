// Presentation destinations only. App and current owner-read endpoints retain
// their existing authority; no query string selects a capability or projection.
export const OWNER_HORSE_PURPOSES = Object.freeze({
  training: { key: "training", title: "Training Notes", home: "/my-horses/training", action: "View training notes", description: "Choose a horse to view returned shared training updates, lessons and riding instructions." },
  health: { key: "health", title: "Health", home: "/my-horses/health", action: "View health", description: "Choose a horse to view its recorded health information and documents." },
  requests: { key: "requests", title: "Requests", home: "/my-horses/requests", action: "View requests", description: "Choose a horse to review recent care requests or ask the barn a question." },
});
export const ownerHorsePurpose = key => Object.prototype.hasOwnProperty.call(OWNER_HORSE_PURPOSES, key) ? OWNER_HORSE_PURPOSES[key] : null;
