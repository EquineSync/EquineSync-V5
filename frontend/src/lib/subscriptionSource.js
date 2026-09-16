// FD-2026-09-11-03 — the source that sold a subscription, as the admin
// surfaces label it. The backend names the provider (`billing_provider`) and
// the manage-through phrase; this file only turns them into labels.
export const SOURCE_LABEL = {
  stripe: "Web (Stripe)",
  apple: "App Store",
  google: "Google Play",
  manual: "Manual",
  comped: "Comped",
};

export const sourceLabel = (sub) => {
  const provider = sub?.billing_provider;
  if (provider && SOURCE_LABEL[provider]) return SOURCE_LABEL[provider];
  return sub?.manage_through || "—";
};

export const isStoreManaged = (sub) =>
  Boolean(sub && (sub.store_managed || sub.billing_provider === "apple" || sub.billing_provider === "google"));

// Shown on a store-bought subscription wherever an admin might look for a
// Stripe action: the store handles its own money.
export const storeManagedAdminNote = (sub) =>
  `Managed through ${sub?.manage_through || "the app store"}. Stripe refunds, voids, and credits do not apply; the store handles cancellation and refunds.`;
