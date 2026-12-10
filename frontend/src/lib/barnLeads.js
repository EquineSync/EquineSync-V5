// The barn's leads: management or a trainer (core/barn_scope.BARN_LEAD_ROLES, which require_barn_lead checks). The
// server decides every read and move; this only keeps controls and links away from roles it would refuse.
export const BARN_LEAD_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];

export const isBarnLead = (user) => BARN_LEAD_ROLES.includes(String(user?.role || "").trim().toLowerCase());
