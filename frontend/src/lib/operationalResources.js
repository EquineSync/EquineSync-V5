import { ADMIN_ROLES, ROLE_GROUPS } from "./permissions";
import { isMinorAccount } from "./billingAccess";

const activeIdentity = user => Boolean(user?.id && !user.disabled && ![user.status, user.account_status]
  .some(value => ["disabled", "deleted", "suspended"].includes(String(value || "").trim().toLowerCase())));

export const canReadWaitlist = user => activeIdentity(user) && ROLE_GROUPS.operations.includes(user.role);

// Contextual entry points use the current App route roles. The waitlist stays
// with the operations routes; Equipment & Tack follows its own route group,
// which admits the barn owner (FF-25-R009). The API remains the action authority.
export const getOperationalResources = ({ user, barnId, locked = false }) => {
  if (locked || !activeIdentity(user) || typeof barnId !== "string" || !barnId.trim()) return [];
  const entries = [];
  if (canReadWaitlist(user)) entries.push({ to: "/waitlist", label: "Waitlist" });
  if (ROLE_GROUPS.equipment.includes(user.role)) entries.push({ to: "/equipment", label: "Equipment & Tack" });
  if (ROLE_GROUPS.financial.includes(user.role) && !isMinorAccount(user)) {
    entries.push({ to: "/expenses", label: "Expenses" });
  }
  return entries;
};

// Mirrors current operations:write, including explicit current delegations.
// An ordinary working_student is a reader; the role alone grants no writes.
export const canManageWaitlist = user => Boolean(activeIdentity(user) && (
  [...ADMIN_ROLES, "trainer", "groom"].includes(user.role)
  || (Array.isArray(user.delegated_capabilities) && user.delegated_capabilities.includes("operations:write"))
));
