// Who sees billing (FD-2026-10-02-41). Mirrors backend/core/billing_access.py:
// a payer is a horse owner or a parent; an account whose holder is a minor
// sees no billing surface, whatever its role. The server enforces it; this
// only decides what to draw.
const MINOR_STATUSES = ["minor_13_to_17", "under_13", "unknown"];
export const PAYER_ROLES = ["horse_owner", "parent"];

export const isMinorAccount = (user) => MINOR_STATUSES.includes(String(user?.minor_status || "").trim().toLowerCase());
export const isBillingPayer = (user) => !isMinorAccount(user) && (user?.billing_capabilities ? user.billing_capabilities.my_bills === true : PAYER_ROLES.includes(user?.role));
