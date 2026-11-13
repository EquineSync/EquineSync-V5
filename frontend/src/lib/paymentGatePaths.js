// Founder, 10 Nov 2026: payment info before access. A self-serve horse owner with no paid plan in force (the server's
// payment_required, core/paywall_gate.py) reaches these pages only: where they pay, where Stripe returns them after
// paying, and their settings. Shared by the route gate (components/PaymentGate.jsx) and the 402 handler (lib/api.js).
// Support too (lead, 13 Nov 2026): the API answers support tickets whatever the plan, and a person stuck at payment
// must be able to ask for help.
export const PAYMENT_REQUIRED_PATHS = ["/billing/subscription", "/billing/success", "/settings", "/support"];

export const allowedWhilePaymentRequired = (pathname) =>
  PAYMENT_REQUIRED_PATHS.some((p) => pathname === p || (pathname || "").startsWith(`${p}/`));

// The subscription states the server counts as a paid plan in force (store_subscriptions.ENTITLEMENT_ACTIVE_STATUSES).
export const IN_FORCE_STATUSES = new Set(["active", "trialing", "past_due"]);
