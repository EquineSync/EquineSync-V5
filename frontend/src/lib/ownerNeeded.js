// Founder C66 (b): a horse still in the barn's care with no owner set is "owner needed" for management until an
// owner is chosen. The same rule as the setup readiness list (backend/routes/onboarding.py horse_still_here and the
// owner fields of core/leasee_grants.py), so the badge and the list never disagree.
export const MANAGEMENT_ROLES = ["admin", "barn_owner", "barn_manager"];
const OWNER_FIELDS = ["owner_id", "primary_owner_id", "owner_user_id"];
const OWNER_LIST_FIELDS = ["secondary_owner_ids", "owner_user_ids"];

export const horseStillHere = (h) => !h.archived_at && h.lifecycle_state !== "merged"
  && h.life_status !== "deceased" && !["archived", "inactive"].includes(h.status || "active");

export const ownerNeeded = (h) => Boolean(h) && horseStillHere(h)
  && !OWNER_FIELDS.some((f) => h[f]) && !OWNER_LIST_FIELDS.some((f) => (h[f] || []).length);

export const seesOwnerNeeded = (user) => MANAGEMENT_ROLES.includes(String(user?.role || "").toLowerCase());
